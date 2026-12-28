"""One source review and one delivery review per upstream capability.

Source equality alone missed a fork-only hook that bypassed search. Keep the
delivery checks here and the real entry point probes in test_portable_runtime
and test_recall_parity. The fixture contains public paths and digests only.
"""
import ast
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from _bash import BASH

ROOT = Path(__file__).resolve().parents[1]
LOCK = json.loads((ROOT / "tests/fixtures/upstream-surface.json").read_text(encoding="utf-8"))
CASES = LOCK["cases"]
DIST = ROOT / "dist"


def digest(p):
    return hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def test_inventory_is_closed():
    assert len({row[0] for row in CASES}) == len(CASES)
    assert set(LOCK["source"]) == {row[1] for row in CASES}
    assert set(LOCK["reviewed"]) <= set(LOCK["source"])
    for group, folder, pattern in [
        ("C", "commands", "*.md"), ("A", "adapters", "*/adapter.sh"),
        ("R", "scripts/research", "**/*.py"), ("FY", "references", "**/*"),
    ]:
        files = {p.relative_to(ROOT).as_posix() for p in (ROOT / folder).glob(pattern)
                 if p.is_file() and p.name != "__init__.py"}
        assert files == {r[1] for r in CASES if r[0][0] in group}
    manual = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    schedules = re.findall(r"^### `obsidian-([^\s`]+)` - ", manual, re.M)
    assert set(schedules) == {r[3] for r in CASES if r[0].startswith("N")}
    server = ROOT / "integrations/obsidian-mcp-server/server.py"
    tools = re.findall(r"@mcp.tool\(\)\s+def (\w+)", server.read_text(encoding="utf-8"))
    assert set(tools) == {r[3] for r in CASES if r[0].startswith("M")}


@pytest.fixture(scope="module")
def deliverables():
    for extra in [[], ["--portable"]]:
        subprocess.run([BASH, "scripts/build.sh", *extra], cwd=ROOT, check=True)
    return ROOT / "dist-portable/agent-skills/skills/obsidian-core", ROOT / "dist-portable/gemini-cli/.gemini"


def review_source(key, rel, marker):
    source = ROOT / rel
    expected = LOCK["reviewed"].get(rel, LOCK["source"][rel])
    assert digest(source) == expected, f"{key}: review upstream and delivery before changing lock"
    text = source.read_text(encoding="utf-8")
    assert text.strip() and marker in text
    if source.suffix == ".py":
        compile(text, str(source), "exec")
    if source.suffix == ".sh" or rel == "bin/osb":
        subprocess.run([BASH, "-n", str(source)], check=True)
    if source.suffix == ".json":
        if rel.endswith(".hook.example.json"):
            text = "\n".join(s for s in text.splitlines() if not s.lstrip().startswith("//"))
        json.loads(text)


def review_delivery(key, rel, marker, name, kits):
    core, gemini = kits
    source = ROOT / rel
    group = key[0]
    if group in "CKU":
        cmd = source.stem
        for p in [core.parent / cmd / "SKILL.md", gemini / "commands" / source.name,
                  DIST / "claude-code" / rel]:
            body = p.read_text(encoding="utf-8")
            assert marker in body and cmd in body
            if group == "K":
                assert "Google Calendar" in body
        assert digest(core / rel) == digest(source)
    elif group == "A":
        assert (DIST / name / "INSTALL.md").is_file()
        assert any((DIST / name).rglob("obsidian-save*"))
    elif group == "N":
        for kit in kits:
            result = subprocess.check_output([sys.executable, str(kit / "scripts/maintenance.py"),
                                              name], text=True, encoding="utf-8")
            assert result.strip() in source.read_text(encoding="utf-8")
    elif group in "PY":
        for kit in kits:
            target = "references/operating-manual.md" if group == "P" else rel
            assert marker in (kit / target).read_text(encoding="utf-8")
    elif group in "MQ":
        for kit in kits:
            target = kit / rel
            assert digest(target) == digest(source)
            if group == "M":
                tree = ast.parse(target.read_text(encoding="utf-8"))
                method, = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
                assert "mcp.tool()" in [ast.unparse(d) for d in method.decorator_list]
    elif group == "D":
        for kit in kits:
            assert digest(kit / rel) == digest(source)
            assert marker in (kit / rel).read_text(encoding="utf-8")
    elif group == "H":
        target = DIST / "claude-code" / rel
        assert digest(target) == digest(source)
        if marker:
            for rule in json.loads(target.read_text(encoding="utf-8"))["hooks"][marker]:
                for action in rule["hooks"]:
                    assert (target.parent / action["command"].rstrip('"').split("/")[-1]).is_file()
    elif rel.startswith(("scripts/", "references/")):
        for kit in kits:
            target = kit / rel
            if rel.startswith("scripts/"):
                assert digest(target) == digest(source)
            else:
                assert target.stat().st_size >= source.stat().st_size * 0.9
    elif group in "TL":
        impl = source.parent / ("telegram_journal.py" if group == "T" else "src/lint.ts")
        assert digest(impl) == LOCK["source"][impl.relative_to(ROOT).as_posix()]
    else:
        # Standalone packages and installer assets are shipped in the source tree.
        assert source.resolve().is_relative_to(ROOT)
        # Check that an actual source release includes the file (including
        # ignored-by-default plugin package metadata), with the right mode.
        entry = subprocess.check_output(
            ["git", "ls-files", "--stage", "--", rel], text=True, cwd=ROOT)
        assert entry.endswith("\t" + rel + "\n")
        if rel in {"bin/osb", "install.sh", "scripts/build.sh"}:
            assert entry.startswith("100755")
        if rel == "update.sh":
            assert "bash update.sh" in (ROOT / "README.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("key,rel,marker,name", CASES, ids=[r[0] for r in CASES])
def test_feature(key, rel, marker, name, deliverables):
    review_source(key, rel, marker)
    review_delivery(key, rel, marker, name, deliverables)
