# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Attach verified line references to new conflict reports, never to source notes."""
from __future__ import annotations

import os
import re
import time
from pathlib import Path

from note_io import NoteChangedError, read_exact, write_exact_if_unchanged


def snapshot(root: Path) -> set[Path] | None:
    """On an incomplete pre-scan skip the post-write operation altogether."""
    from memory_context import FOLDERS

    paths = set()
    deadline = time.monotonic() + 2
    errors = []
    for name in FOLDERS:
        start = root / name
        if not start.is_dir() or start.resolve() != start:
            continue
        for base, dirs, files in os.walk(start, onerror=errors.append):
            if errors or time.monotonic() > deadline:
                return None
            dirs[:] = [d for d in dirs if not d.startswith((".", "_"))]
            paths.update(Path(base) / f for f in files if f.endswith(".md"))
    return None if errors else paths


def _sources(report):
    from memory_context import vault_ops

    fields = vault_ops._fm_fields(report)
    if fields.get("type") != "conflict" or fields.get("status") != "open":
        return []
    links = vault_ops._wikilinks(str(fields.get("sources", "")))
    if len(set(links)) < 2 or len(links) > 10:
        return []
    return list(dict.fromkeys(link.removesuffix(".md") + ".md" for link in links))


def _locations(report, notes):
    missing = []
    for rel in _sources(report):
        if rel not in notes or re.search(r"[|\x00-\x1f\x60<>]", rel):
            return []
        # Only a unique, full line of prose counts. A repeated quote is ambiguous.
        body = notes[rel].splitlines()
        start = body.index("---", 1) + 1 if body[:1] == ["---"] and "---" in body[1:] else 0
        matches = [n for n, line in enumerate(body[start:], start + 1)
                   if len(line.strip()) >= 5 and not line.startswith(("#", "---", "~~~", "```"))
                   and line.strip() in report]
        if len(matches) != 1:
            return []
        cited = re.findall(re.escape(rel) + r":(\d+)", report)
        if cited and set(cited) != {str(matches[0])}:
            return []
        if not cited:
            missing.append(f"- `{rel}:{matches[0]}`")
    return missing


def complete(root: Path, before: set[Path] | None) -> int:
    """Never follow paths from a report. Look up links only in screened candidates."""
    from memory_context import candidates

    if before is None:
        return 0
    after = snapshot(root)
    if not after or not after - before:
        return 0
    fresh = after - before
    deadline = time.monotonic() + 3
    reports = {}
    sources = set()
    for rel, text, _ in candidates(root, deadline, only=fresh):
        links = _sources(text)
        if links:
            reports[root / rel] = text
            sources.update(links)
    if not reports:
        return 0
    # Use a whitelist of previously enumerated files, never a supplied path.
    targets = {p for p in before if p.relative_to(root).as_posix() in sources}
    notes = {rel: text for rel, text, _ in candidates(root, deadline, only=targets)}
    count = 0
    for path, text in reports.items():
        missing = _locations(text, notes)
        if not missing or path.resolve() != path or path.stat().st_nlink != 1:
            continue
        old = read_exact(path)
        if old is None or old.removeprefix("\ufeff").replace("\r\n", "\n") != text:
            continue
        nl = "\r\n" if "\r\n" in old else "\n"
        tail = nl.join(["", "", "## Source locations", "", *missing, ""])
        try:
            write_exact_if_unchanged(path, old + tail, old)
        except NoteChangedError:
            continue
        count += 1
    return count
