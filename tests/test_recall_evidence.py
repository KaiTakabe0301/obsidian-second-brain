"""Use independent copies of the same synthetic vault for each host and test."""
import os
import shutil
import subprocess
import sys

import pytest
from _bash import BASH
from test_recall_parity import ROOT, recall

VAULT = ROOT / "tests/fixtures/recall-vault"
QUERY = "Vega の本番の同時実行数はいくつ？"


@pytest.fixture
def vault(tmp_path):
    return shutil.copytree(VAULT, tmp_path / "Vega")


@pytest.fixture(scope="module", params=["source", "portable"])
def kit(request):
    if request.param == "source":
        return ROOT
    subprocess.run([BASH, "scripts/build.sh", "--portable"], cwd=ROOT, check=True)
    return ROOT / "dist-portable/agent-skills/skills/obsidian-core"


@pytest.fixture(params=["codex", "claude"])
def ask(vault, request, kit):
    return lambda q: recall(vault, request.param, "prompt", q, toolkit=kit)


def test_decision_and_evidence(ask):
    for question in ("Atlas の保存先と理由は？", "Atlas はなぜ SQLite を選定したの？",
                     "Why did Atlas choose SQLite?"):
        result = ask(question)
        assert all(x in result for x in ("SQLite", "オフライン", "運用コスト"))
        assert "互換性" not in result and len(result) <= 900
    assert "オフライン" not in ask("Atlas の保存先は？")


def test_unregistered_conflict(ask, vault):
    assert not ask(QUERY)
    other = vault / "Knowledge/Vega Beta.md"
    other.write_text("Vega の検証の同時実行数は 7。", encoding="utf-8")
    answer = ask(QUERY)
    assert " 4" in answer and " 7" not in answer


def test_read_baseline(vault, kit):
    env = dict(os.environ, OBSIDIAN_VAULT_PATH=str(vault), OBSIDIAN_ENV_FILE=str(vault / "absent"))
    data = subprocess.check_output([
        sys.executable, "-c",
        "import sys; sys.path.insert(0,'integrations/obsidian-mcp-server'); "
        "from vault_ops import search; print([r['path'] for r in search(sys.argv[1], semantic=False)])",
        QUERY], env=env, cwd=kit, text=True)
    assert "Vega Alpha.md" in data and "Vega Beta.md" in data


def conflict(vault):
    report = vault / "Knowledge/Dispute.md"
    body = ('---\ntype: conflict\nstatus: open\nsources: ["[[Knowledge/Vega Alpha]]", '
            '"[[Knowledge/Vega Beta]]"]\n---\n')
    for name in ("Alpha", "Beta"):
        note = vault / f"Knowledge/Vega {name}.md"
        quote = note.read_text(encoding="utf-8").splitlines()[-1]
        body += f"\n- [[Knowledge/Vega {name}]]: 「{quote}」\n"
    report.write_text(body, encoding="utf-8")
    return report


def test_omitted_locations(vault, monkeypatch, tmp_path):
    from argparse import Namespace

    from test_idle_save_hook import _load_module

    idle = _load_module()
    before = {p: p.read_bytes() for p in vault.rglob("*.md")}
    monkeypatch.setattr(idle, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(idle, "run_claude", lambda *args: int(not conflict(vault)))
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_MIN_CHARS", "0")
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_NOTIFY", "0")
    transcript = tmp_path / "chat.jsonl"
    transcript.write_text('{"type":"user","message":{"role":"user","content":"Vega hold"}}\n',
                          encoding="utf-8")
    idle.fire(Namespace(session="fixture", vault=vault, transcript=transcript, delay=0))
    updated = (vault / "Knowledge/Dispute.md").read_text(encoding="utf-8")
    for name in ("Alpha", "Beta"):
        assert f"Knowledge/Vega {name}.md:11" in updated
    assert all(p.read_bytes() == content for p, content in before.items())


@pytest.mark.parametrize("condition", ["ambiguous", "private", "prior", "link", "changed"])
def test_no_blind_repairs(vault, condition, tmp_path):
    from test_idle_save_hook import _load_module

    idle = _load_module()
    source = vault / "Knowledge/Vega Alpha.md"
    if condition == "prior":
        conflict(vault)
    before = idle.evidence_snapshot(vault)
    assert before
    report = conflict(vault)
    data = source.read_text(encoding="utf-8")
    if condition == "ambiguous":
        source.write_text(data + data.splitlines()[-1] + "\n", encoding="utf-8")
    if condition == "private":
        source.write_text(data.replace("[test]", "[private]"), encoding="utf-8")
    if condition == "link":
        source.rename(tmp_path / "outside.md")
        source.symlink_to(tmp_path / "outside.md")
    if condition == "changed":
        source.write_text(data.replace(" 4", " 5"), encoding="utf-8")
    old = report.read_bytes()
    idle.complete_evidence(vault, before)
    assert report.read_bytes() == old


def test_reason_section(ask, vault):
    p = vault / "Knowledge/Atlas Store.md"
    p.write_text('---\ntype: adr\nstatus: accepted\ndecision: "Atlas uses SQLite"\n---\n'
                 '## Rationale\n- Local reads\n- Works offline\n'
                 '## History\nReason: retired option\n## Requirements\n理由は旧案。\n',
                 encoding="utf-8")
    answer = ask("Atlas の選定理由は？")
    assert "Local reads" in answer and "Works offline" in answer
    assert "retired" not in answer and "旧案" not in answer


def test_numeric_scope_and_order(ask, vault):
    a, b = (vault / f"Knowledge/Vega {k}.md" for k in ("Alpha", "Beta"))
    a.write_text("Vega の本番の同時実行数は 4。", encoding="utf-8")
    b.write_text("Vega の検証の同時実行数は 7。", encoding="utf-8")
    staging = ask("Vega の検証の同時実行数は？")
    assert " 7" in staging and " 4" not in staging
    a.write_text("2026-01-02 Vega production concurrency: 4", encoding="utf-8")
    b.write_text("2026-01-01 Vega production concurrency: 7", encoding="utf-8")
    answer = ask("Vega production concurrency")
    assert " 4" in answer and " 7" not in answer
    a.write_text("Vega production concurrency: 4", encoding="utf-8")
    b.write_text("Vega production concurrency: 7", encoding="utf-8")
    assert not ask("Vega production concurrency")
    b.write_text("Vega production concurrency: 4", encoding="utf-8")
    assert " 4" in ask("Vega production concurrency")


@pytest.mark.parametrize("job,code", [("nightly", 0), ("nightly", 1), ("health-check", 0)])
def test_scheduled_evidence_only_on_successful_nightly(vault, job, code, monkeypatch, tmp_path):
    from types import SimpleNamespace

    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import maintenance

    monkeypatch.setenv("OBSIDIAN_ENV_FILE", str(tmp_path / "absent"))
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_PROTECT_TAGS", "")
    monkeypatch.delenv("OBSIDIAN_IDLE_SAVE_CHILD", raising=False)
    monkeypatch.setattr(maintenance.idle, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(maintenance.shutil, "which", lambda _: "fake")
    monkeypatch.setattr(maintenance, "instructions", lambda *args: "test")
    monkeypatch.setattr(maintenance.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=code,
                                                                                      path=conflict(vault)))
    assert maintenance.run(job, "codex", vault) == code
    report = (vault / "Knowledge/Dispute.md").read_text(encoding="utf-8")
    assert ("Alpha.md:11" in report) == (job == "nightly" and code == 0)


def test_no_location_duplication(vault):
    from test_idle_save_hook import _load_module

    idle = _load_module()
    before = idle.evidence_snapshot(vault)
    report = conflict(vault)
    report.write_text(report.read_text(encoding="utf-8") + "Knowledge/Vega Alpha.md:11\n",
                      encoding="utf-8")
    for _ in range(2):
        idle.complete_evidence(vault, before)
    for side in ("Alpha", "Beta"):
        assert report.read_text(encoding="utf-8").count(f"{side}.md:11") == 1


def test_withheld_reason_and_different_scope(ask, vault):
    p = vault / "Knowledge/Atlas Store.md"
    p.write_text('---\ntype: adr\nstatus: accepted\ndecision: "Atlas uses SQLite"\n---\n'
                 '## Rationale\n- Linux: cloud\n- Mac: local\n- [[Disputed]]\n'
                 '## History\n## 理由\n理由は旧案。\n', encoding="utf-8")
    (p.parent / "Question.md").write_text(
        '---\ntype: conflict\nstatus: open\nsources: ["[[Disputed]]"]\n---\n', encoding="utf-8")
    result = ask("Atlas Mac の理由は？")
    assert "local" in result and "cloud" not in result and "Disputed" not in result
    assert "旧案" not in result


def test_structured_reasons_take_priority_over_repeated_prose(ask, vault):
    p = vault / "Knowledge/Atlas Store.md"
    p.write_text('---\ntype: adr\nstatus: accepted\ndecision: "Atlas uses SQLite"\n---\n'
                 '## For future agent\nAn extra reason for the decision was confirmed.\n'
                 '## Decision\nSQLite was chosen because it is inexpensive.\n'
                 '## Rationale\n- Cost\n- Offline support\n', encoding="utf-8")
    answer = ask("Why did Atlas choose SQLite?")
    assert "Cost" in answer and "Offline support" in answer


def test_unmarked_within_and_across_notes(ask, vault):
    a, b = (vault / f"Knowledge/Vega {k}.md" for k in ("Alpha", "Beta"))
    b.write_text("## History\nVega の同時実行数は 9。", encoding="utf-8")
    a.write_text("Vega の同時実行数は 4。Vega の同時実行数は 7。", encoding="utf-8")
    assert not ask(QUERY)
    a.write_text("Vega の同時実行数は 4。", encoding="utf-8")
    assert " 4" in ask(QUERY)
    b.write_text("Vega の同時実行数は 7。", encoding="utf-8")
    assert not ask(QUERY)


def test_reason_does_not_cross_projects(ask, vault):
    other = vault / "Knowledge/Altair Store.md"
    other.write_text("---\ntype: adr\nstatus: accepted\ndecision: Altair は SQLite\n---\n"
                     "## Rationale\n理由は低遅延。\n", encoding="utf-8")
    answer = ask("Altair の保存先と理由は？")
    assert "低遅延" in answer and "Atlas" not in answer and "オフライン" not in answer
    other.write_text("## For future agent\nAltair の保存先と理由は対象外。", encoding="utf-8")
    answer = ask("Atlas の保存先と理由は？")
    assert "オフライン" in answer and "Altair" not in answer
