"""Synthetic regression cases. Exercise the hook output, not just search rankings."""
import os
import subprocess
import sys

import pytest
from _bash import BASH
from test_recall_parity import ROOT, recall

HOSTS = ["claude", "codex"]
QUERY = "Mac への Orion apply は済んだ？"
RECORD = """## For future agent
Orion was applied to Mac at 01:25. Four active jobs confirmed at 01:28.
## Requirements
2026-01-02 01:19 Mac への Orion apply は未実施。
## Delivered
- 01:25 Orion apply 実行済み。
- 01:28 4件の登録を確認。
"""


@pytest.fixture
def task(tmp_path):
    (tmp_path / "_CLAUDE.md").touch()
    path = tmp_path / "Tasks/Orion Mac.md"
    path.parent.mkdir()
    path.write_text(RECORD, encoding="utf-8")
    return path


@pytest.fixture(scope="module")
def kit():
    subprocess.run([BASH, "scripts/build.sh", "--portable"], cwd=ROOT, check=True)
    return ROOT / "dist-portable/agent-skills/skills/obsidian-core"


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("event", ["prompt", "SessionStart"])
def test_search_through_distribution(task, tmp_path, host, event, kit):
    # Evaluate the upstream lexical path independently; a passing rank is insufficient.
    env = dict(os.environ, OBSIDIAN_VAULT_PATH=str(tmp_path),
               OBSIDIAN_ENV_FILE=str(tmp_path / "absent"))
    result = subprocess.check_output([
        sys.executable, "-c",
        "import sys; sys.path.insert(0,'integrations/obsidian-mcp-server'); "
        "from vault_ops import search; print(search(sys.argv[1], semantic=False)[0]['snippet'])",
        QUERY], cwd=kit, env=env, text=True)
    assert "01:25" in result
    out = recall(tmp_path, host, event, QUERY, toolkit=kit)
    assert ("01:25" in out or "01:28" in out) and "未実施" not in out


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("order", [True, False])
def test_timestamp_not_line_order(task, tmp_path, host, order):
    lines = ["2026-02-28 23:55 Orion apply 未実施", "2026-03-01 00:05 Orion apply 実施済み"]
    task.write_text("\n".join(lines if order else reversed(lines)), encoding="utf-8")
    out = recall(tmp_path, host, "prompt", QUERY)
    assert "実施済み" in out and "未実施" not in out


@pytest.mark.parametrize("host", HOSTS)
def test_state_history_and_conflict(task, tmp_path, host):
    task.write_text("## Requirements\nOrion Mac apply pending\n"
                    "## Current State\nOrion applied successfully\n"
                    "## History\nOrion Mac apply deferred\n", encoding="utf-8")
    out = recall(tmp_path, host, "prompt", QUERY)
    assert "successfully" in out and "pending" not in out and "deferred" not in out
    old = recall(tmp_path, host, "prompt", "Orion の変更履歴を教えて")
    assert "History" in old and "deferred" in old
    (task.parent / "Conflict.md").write_text(
        '---\ntype: conflict\nstatus: open\nsources: ["[[Tasks/Orion Mac]]"]\n---\n',
        encoding="utf-8")
    assert not recall(tmp_path, host, "prompt", QUERY)
    assert not recall(tmp_path, host, "prompt", "Orion history")


@pytest.mark.parametrize("host", HOSTS)
def test_completed_task_does_not_resurrect_pending(task, tmp_path, host):
    task.write_text("---\ntype: task\nstatus: completed\n---\n" + RECORD, encoding="utf-8")
    assert "未実施" not in recall(tmp_path, host, "prompt", QUERY)


@pytest.mark.parametrize("host", HOSTS)
def test_same_title_different_environment(task, tmp_path, host):
    task.write_text("## Current State\nOrion Mac apply 完了\nOrion Linux apply pending\n",
                    encoding="utf-8")
    assert "Linux apply pending" in recall(tmp_path, host, "prompt", "Orion Linux apply")


@pytest.mark.parametrize("host", HOSTS)
def test_ambiguous_and_sensitive_history(task, tmp_path, host):
    task.write_text("## Current State\nOrion apply 未実施\nOrion apply 実行済み\n",
                    encoding="utf-8")
    assert not recall(tmp_path, host, "prompt", QUERY)
    task.write_text("---\ntags: [private]\n---\n## History\nOrion apply private\n",
                    encoding="utf-8")
    assert not recall(tmp_path, host, "prompt", "Orion history")


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("job", ["save", "nightly", "health-check"])
def test_distributed_write_contract(kit, tmp_path, job, host):
    (tmp_path / "_CLAUDE.md").touch()
    script = """import sys
from pathlib import Path
sys.path.insert(0, "scripts")
import maintenance as m
path, job, host = sys.argv[1:]
if job == 'save':
    print(m.idle.build_prompt(Path(path), 'example', '', 1, 'Orion', host))
else:
    print(m.instructions(job, Path(path), host))
"""
    text = subprocess.check_output([sys.executable, "-c", script, str(tmp_path), job, host],
                                   cwd=kit, text=True)
    if job == "save":
        for word in ("CREATE", "UPDATE", "SKIP", "SUPERSEDE", "CONFLICT", "LINK",
                     "## Current State", "## History", "For future agent", "same claim"):
            assert word in text
    else:
        for word in ("within each note", "Tasks", "Current State", "coverage", "same scope"):
            assert word in text
        if job == "nightly":
            assert "Do NOT rewrite" in text and "Do not duplicate" in text
        else:
            assert "only report" in text and "UNTRUSTED REPORT DATA" in text


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("title", [True, False])
def test_mixed_transition_preserves_latest_clause(task, tmp_path, host, title):
    task.write_text("## Requirements\n2026-01-02 01:19 Orion apply 未実施。\n"
                    "## Delivered\n- 01:19 時点で未登録。01:25 Orion apply 実行済み。\n",
                    encoding="utf-8")
    if not title:
        task.rename(task.with_name("Release.md"))
    result = recall(tmp_path, host, "prompt", QUERY)
    assert "実行済み" in result and "未登録" not in result and "未実施" not in result


@pytest.mark.parametrize("host", HOSTS)
def test_current_synopsis_beats_past_when_title_differs(task, tmp_path, host):
    task.rename(task.with_name("Release.md")).write_text(
        "## For future agent\nOrion was deployed.\n"
        "## Requirements\nOrion Mac apply pending\n", encoding="utf-8")
    result = recall(tmp_path, host, "prompt", QUERY)
    assert "deployed" in result and "pending" not in result


@pytest.mark.parametrize("host", HOSTS)
def test_blocked_current_must_not_fall_back_to_old_requirements(task, tmp_path, host):
    task.write_text("## Requirements\nOrion Mac apply pending\n"
                    "## Current State\nOrion deployed [[Unknown]]\n", encoding="utf-8")
    (task.parent / "Conflict.md").write_text(
        '---\ntype: conflict\nstatus: open\nsources: ["[[Unknown]]"]\n---\n',
        encoding="utf-8")
    assert not recall(tmp_path, host, "prompt", QUERY)


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("old", ["pending", "未実施"])
def test_older_verbose_hit_and_undated_ambiguity(tmp_path, task, host, old):
    rows = [f"Orion Mac apply {old}", "Orion Mac completed"]
    task.write_text("## Current State\n" + "\n".join(rows), encoding="utf-8")
    assert not recall(tmp_path, host, "prompt", QUERY)
    task.write_text("## Current State\n2026-01-01 " + rows[0] + "\n2026-02-01 " + rows[1],
                    encoding="utf-8")
    result = recall(tmp_path, host, "prompt", QUERY)
    assert "completed" in result and old not in result


@pytest.mark.parametrize("host", HOSTS)
def test_unrelated_note_must_not_win_on_mtime(tmp_path, task, host):
    old = task.with_name("Orion deployment.md")
    old.write_text("---\ntype: task\nstatus: superseded\n---\nOrion Mac apply 未実施",
                   encoding="utf-8")
    os.utime(task, (1500000000, 1500000000))
    assert "未実施" not in recall(tmp_path, host, "prompt", QUERY)
    assert not recall(tmp_path, host, "prompt", "Andromeda benchmark")


@pytest.mark.parametrize("host", HOSTS)
def test_inactive_tool_compared_with_supported_tools(tmp_path, task, host):
    task.write_text("## Current State\nOrion は Nebula を利用していない。\n"
                    "## History\nOrion では Nebula と Atlas を併用中。\n", encoding="utf-8")
    result = recall(tmp_path, host, "prompt", "Orion は Nebula と Atlas を併用中？")
    assert "利用していない" in result and "併用中" not in result


@pytest.mark.parametrize("host", HOSTS)
def test_unmarked_same_claim_in_different_notes(task, tmp_path, host):
    task.write_text("## Current State\nOrion Mac apply pending\n", encoding="utf-8")
    other = task.with_name("Orion release.md")
    other.write_text("## Current State\nOrion Mac apply completed\n", encoding="utf-8")
    assert not recall(tmp_path, host, "prompt", QUERY)
    task.write_text("## Current State\n2026-01-01 Orion Mac apply pending\n", encoding="utf-8")
    other.write_text("## Current State\n2026-01-02 Orion Mac apply completed\n", encoding="utf-8")
    out = recall(tmp_path, host, "prompt", QUERY)
    assert "completed" in out and "pending" not in out


@pytest.mark.parametrize("host", HOSTS)
def test_unrelated_later_fact_does_not_supersede(task, tmp_path, host):
    task.write_text("## Current State\n2026-01-01 Orion database retention 17 days\n"
                    "2026-02-01 Orion email retention 30 days\n", encoding="utf-8")
    out = recall(tmp_path, host, "prompt", "Orion database retention")
    assert "17 days" in out and "30 days" not in out


@pytest.mark.parametrize("host", HOSTS)
def test_timed_delivery_and_no_implicit_history(task, tmp_path, host):
    task.write_text("## Delivered\n- 01:05 Orion Mac apply pending\n"
                    "- 01:25 Orion Mac apply completed\n", encoding="utf-8")
    out = recall(tmp_path, host, "prompt", QUERY)
    assert "completed" in out and "pending" not in out
    assert not recall(tmp_path, host, "prompt", "Orion 変更履歴")


@pytest.mark.parametrize("host", HOSTS)
def test_later_unrelated_action_is_not_an_update(task, tmp_path, host):
    task.write_text("## Current State\n2026-01-01 Orion database migration pending\n"
                    "2026-03-01 Orion docs completed\n", encoding="utf-8")
    out = recall(tmp_path, host, "prompt", "Orion database migration")
    assert "pending" in out and "docs completed" not in out


@pytest.mark.parametrize("host", HOSTS)
def test_ambiguous_scopes_and_clock_rollover(tmp_path, task, host):
    task.write_text("## Current State\n- 23:59 Orion Mac apply pending\n"
                    "- 00:05 Orion Mac apply completed\n", encoding="utf-8")
    assert not recall(tmp_path, host, "prompt", QUERY)
    task.write_text("## Current State\nOrion Windows apply completed\n", encoding="utf-8")
    assert not recall(tmp_path, host, "prompt", QUERY)


@pytest.mark.parametrize("host", HOSTS)
def test_hidden_current_without_title_match(tmp_path, task, host):
    task.write_text("## Current State\nPending clarification [[Unknown]]\n"
                    "## Requirements\nOrion Mac apply pending\n", encoding="utf-8")
    task.rename(task.with_name("Release.md"))
    (task.parent / "Conflict.md").write_text(
        '---\ntype: conflict\nstatus: open\nsources: ["[[Unknown]]"]\n---\n',
        encoding="utf-8")
    assert not recall(tmp_path, host, "prompt", QUERY)


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("event", ["SessionStart", "prompt"])
def test_partial_delivery_keeps_distinct_platforms(task, tmp_path, host, event):
    task.write_text("## Current State\n- Mac apply: done, 01:25\n"
                    "- Windows apply: 未実施\n## History\nMac apply pending\n",
                    encoding="utf-8")
    out = recall(tmp_path, host, event, QUERY)
    assert "01:25" in out and "pending" not in out
    assert "Windows apply: 未実施" in recall(tmp_path, host, "prompt", "Orion Windows apply")


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("negative,positive", [
    ("未完了", "完了"), ("not done", "done"), ("not completed", "completed"),
])
def test_negation_does_not_count_as_completion(task, tmp_path, host, negative, positive):
    task.write_text(f"## Current State\nOrion migration {negative}\n"
                    f"Orion migration {positive}\n", encoding="utf-8")
    assert not recall(tmp_path, host, "prompt", "Orion migration")


@pytest.mark.parametrize("current,old", [
    ("実施済み", "未実施"), ("completed", "pending"), ("done", "not done"), ("登録済み", "未登録"),
])
@pytest.mark.parametrize("scope,other", [
    ("Mac", "Windows"), ("Linux", "Mac"), ("staging", "production"), ("Codex", "Claude"),
])
def test_order_and_scope_matrix(current, old, scope, other, monkeypatch):
    from itertools import permutations

    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from memory_context import consistent, passages, select_passage, terms

    now = f"2026-02-01 Orion {scope} apply {current}"
    was = f"2026-01-31 Orion {scope} apply {old}"
    foreign = f"2026-03-01 Orion {other} apply {old}"
    query = terms(f"Orion {scope} apply")
    for title in ("Current State", "現在の状態", "実施結果", "Delivered"):
        for lines in permutations([now, was, foreign]):
            body = f"## History\n{was}\n## {title}\n" + "\n".join(lines)
            body += f"\n## Requirements\n{was}"
            candidates = [(k, line) for k, line in passages(body, None) if k >= 0]
            assert select_passage(candidates, query, False) == [now]
    assert consistent({"new": [now], "old": [was]}) == {"new"}
    assert not consistent({"new": [now[11:]], "old": [was[11:]]})
