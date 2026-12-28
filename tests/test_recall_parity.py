"""Run the installed entry point with synthetic, conflicting decisions only."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def recall(root, host, event, query="Orion の保存間隔は何分ですか？", *, toolkit=ROOT):
    env = dict(os.environ, OBSIDIAN_VAULT_PATH=str(root), OBSIDIAN_RECALL_ENABLED="1",
               OBSIDIAN_ENV_FILE=str(root / "absent"), OBSIDIAN_SEARCH_SEMANTIC="1")
    env.pop("OBSIDIAN_IDLE_SAVE_CHILD", None)
    env.pop("OBSIDIAN_IDLE_SAVE_PROTECT_TAGS", None)
    name = "BeforeAgent" if event == "prompt" and host == "gemini" else (
        "UserPromptSubmit" if event == "prompt" else event)
    hook = toolkit / "hooks/obsidian_idle_save.py"
    result = subprocess.run(
        [sys.executable, str(hook), "--agent", host], check=True, capture_output=True,
        input=json.dumps(dict(hook_event_name=name, prompt=query, cwd="/tmp/Orion")),
        text=True, encoding="utf-8", env=env, timeout=8,
    )
    return json.loads(result.stdout or "{}").get("hookSpecificOutput", {}).get("additionalContext", "")


def note(vault, name, meta, minutes):
    (vault / "_CLAUDE.md").touch()
    path = vault / "Knowledge" / (name + ".md")
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"---\ntype: adr\n{meta}\n---\n## For future agent\n"
                    f"Orion の保存間隔は {minutes} 分です。\n", encoding="utf-8")
    when = 1700000000 - minutes * 60
    os.utime(path, (when, when))
    return path


@pytest.mark.parametrize("host", ["codex", "claude", "gemini"])
@pytest.mark.parametrize("event", ["SessionStart", "prompt"])
@pytest.mark.parametrize("old,new", [
    ("status: superseded", "status: accepted"),
    ('relations:\n  superseded_by: ["[[Knowledge/Orion B]]"]', ""),
    ("", 'relations:\n  supersedes: ["[[Knowledge/Orion A]]"]'),
    ("", 'supersedes: "[[Orion A]]"'),
])
def test_supersession(tmp_path, host, event, old, new):
    note(tmp_path, "Orion A", old, 5)
    note(tmp_path, "Orion B", new, 10)
    result = recall(tmp_path, host, event)
    assert "10 分" in result and "5 分" not in result
    assert "relations:" not in result and len(result) <= 900


def test_protected_hits_do_not_consume_the_budget(tmp_path):
    for i in range(25):
        note(tmp_path, f"Orion {i}", "tags: [private]", 5)
    note(tmp_path, "Orion eligible", "status: accepted", 10)
    assert "10 分" in recall(tmp_path, "codex", "prompt")
    assert not recall(tmp_path, "codex", "prompt", "Orion パスワード")


def test_only_retired_and_unproven_claims(tmp_path):
    note(tmp_path, "Orion A", "status: superseded", 5)
    assert not recall(tmp_path, "claude", "prompt")
    note(tmp_path, "Orion B", "status: accepted", 10)
    assert "10 分" in recall(tmp_path, "claude", "prompt")


def test_conflicts_are_never_asserted_as_facts(tmp_path):
    path = note(tmp_path, "Orion question", "status: open", 5)
    path.write_text(path.read_text(encoding="utf-8").replace("type: adr", "type: conflict"),
                    encoding="utf-8")
    assert not recall(tmp_path, "codex", "prompt")


def test_scoped_search_stays_offline_and_respects_empty_scope(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "integrations/obsidian-mcp-server"))
    try:
        import vault_ops
    finally:
        sys.path.pop(0)

    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    note(tmp_path, "Orion public", "status: accepted", 10)
    note(tmp_path, "Orion private", "tags: [private]", 5)
    monkeypatch.setattr(vault_ops, "_embed_query", lambda *_: pytest.fail("embedding requested"))
    assert vault_ops.search("Orion decision", semantic=True, allowed_paths=set()) == []
    path = "Knowledge/Orion public.md"
    found = vault_ops.search("Orion decision", semantic=True, allowed_paths={path})
    assert [x["path"] for x in found] == [path]


@pytest.mark.parametrize("host", ["codex", "claude", "gemini"])
def test_automated_writes_have_conflict_boundaries(tmp_path, host):
    from test_idle_save_hook import _load_module

    hook = _load_module()
    prompt = hook.build_prompt(tmp_path, "example", "", 1, "Orion", host)
    for rule in ["skip it", "relations.supersedes", "relations.superseded_by", "status: open",
                 "Never retire a whole note", "Do not archive, delete, move, or merge"]:
        assert rule in prompt


@pytest.mark.parametrize("host", ["codex", "claude", "gemini"])
@pytest.mark.parametrize("event", ["SessionStart", "prompt"])
def test_current_adr_separates_history_from_decision(tmp_path, host, event):
    note(tmp_path, "Orion A", "status: superseded", 5)
    path = note(tmp_path, "Orion B", 'status: accepted\ndecision: "Orion の保存間隔は 17 分。"\n'
                'relations:\n  supersedes: ["[[Knowledge/Orion A]]"]', 5)
    path.write_text(path.read_text(encoding="utf-8").replace("5 分です。", "旧決定 5 分から 17 分に変更。"), encoding="utf-8")
    project = note(tmp_path, "Orion Project", "status: active", 5)
    project.write_text("---\ntype: project\n---\nOrion の保存間隔は [[Orion A|5 分]]。\n"
                       "## History\nOrion の保存間隔は 5 分。\n## Links\nOrion guide\n", encoding="utf-8")
    result = recall(tmp_path, host, event)
    assert "17 分" in result and "5 分" not in result


@pytest.mark.parametrize("host", ["codex", "claude", "gemini"])
@pytest.mark.parametrize("sources", [
    ' ["[[Knowledge/Orion A|old]]", "[[Orion B#quote]]"]',
    '\n  - "[[Knowledge/Orion A.md]]"\n  - "[[Orion B]]"',
])
def test_open_conflict_withholds_sources_until_resolved(tmp_path, host, sources):
    note(tmp_path, "Orion A", "status: active", 5)
    note(tmp_path, "Orion B", "status: active", 7)
    note(tmp_path, "Orion C", "status: accepted", 17)
    decisions = tmp_path / "wiki/decisions"
    decisions.mkdir(parents=True)
    question = decisions / "Orion question.md"
    question.write_text(f"---\ntype: conflict\nstatus: open\nsources:{sources}\n"
                        "related-projects: ['[[Orion C]]']\n---\nOrion の保存間隔は 5 分か 7 分。\n", encoding="utf-8")
    result = recall(tmp_path, host, "prompt")
    assert "17 分" in result and "5 分" not in result and "7 分" not in result.replace("17 分", "")
    question.write_text(question.read_text(encoding="utf-8").replace("status: open", "status: resolved"), encoding="utf-8")
    assert "5 分" in recall(tmp_path, host, "prompt")


def test_wiki_current_decision_and_history_only(tmp_path):
    old = note(tmp_path, "Orion history", "status: active", 5)
    old.write_text("## 変更履歴\nOrion の保存間隔は 5 分。\n### Sources\nOrion 5 分。\n", encoding="utf-8")
    assert not recall(tmp_path, "claude", "prompt")
    dest = tmp_path / "wiki/decisions"
    dest.mkdir(parents=True)
    note(tmp_path, "Orion current", "status: accepted", 17).rename(dest / "Orion current.md")
    assert "17 分" in recall(tmp_path, "claude", "prompt")


def test_commented_metadata_and_short_links(tmp_path):
    note(tmp_path, "Orion retired", 'status: "superseded"  # retained', 5)
    note(tmp_path, "Orion memo", "status: accepted", 7)
    path = note(tmp_path, "Orion conflict", "status: open", 7)
    path.write_text('---\ntype: "conflict" # issue\nstatus: open\n'
                    'sources: ["[[Knowledge/Orion memo]]"]\n---\nOrion の保存間隔は 7 分。\n', encoding="utf-8")
    project = note(tmp_path, "Orion project", "status: active", 7)
    project.write_text("Orion の保存間隔は [[Orion memo|7 分]]。\n", encoding="utf-8")
    assert not recall(tmp_path, "codex", "prompt")
