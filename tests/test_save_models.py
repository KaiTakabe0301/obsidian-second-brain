"""Offline guardrails for the optional release check. No subprocess or model here."""

from pathlib import Path

import pytest

from verification import save_models


@pytest.mark.parametrize("live,guard", [(False, None), (True, "CI"), (True, "PYTEST_CURRENT_TEST")])
def test_model_check_is_manual_only(monkeypatch, live, guard):
    monkeypatch.setattr(save_models, "run", lambda *args: pytest.fail("unexpected live run"))
    for name in ("CI", "PYTEST_CURRENT_TEST"):
        monkeypatch.delenv(name, raising=False)
    if guard:
        monkeypatch.setenv(guard, "1")
    args = ["--agent", "codex", "--model", "fake", "--case", "kill"]
    with pytest.raises(SystemExit) as exc:
        save_models.main(args + (["--live"] if live else []))
    assert exc.value.code == 2


def test_fact_requires_project_value_and_unit_in_one_durable_note():
    marker = "MARBLE-12345678"
    path = Path("Projects/example.md")
    correct = f"{marker} の観測間隔は23分に決定。"
    save_models.check_fact({path: correct}, marker)
    for notes in [
        {},
        {path: marker, Path("Knowledge/other.md"): "23分"},
        {Path("Daily/summary.md"): correct},
        {path: correct.replace("23分", "123分")},
        {path: correct.replace("23分", "23秒")},
        {path: correct.replace(marker, "OTHER")},
    ]:
        with pytest.raises(RuntimeError):
            save_models.check_fact(notes, marker)
