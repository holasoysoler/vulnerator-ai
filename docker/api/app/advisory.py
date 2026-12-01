"""Deterministic advisory lookup over the checked-in markdown corpus.

No embeddings, no network: query terms are matched as substrings against the
heading blocks parsed from every *.md file under CORPUS_DIR.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

CORPUS_DIR = Path(os.environ.get("CORPUS_DIR", "/corpus/purple-team"))
MAX_TEXT = 1200
_HEADING = re.compile(r"^#{1,3}\s+(.*)$")
_TERM = re.compile(r"[^a-z0-9]+")

_blocks: list[dict[str, Any]] | None = None


def _parse_doc(path: Path) -> list[dict[str, Any]]:
    """Split one markdown file into blocks on #/##/### lines."""
    blocks: list[dict[str, Any]] = []
    heading = ""
    body: list[str] = []

    def flush() -> None:
        text = "\n".join(body).strip()
        if text:
            blocks.append({"heading": heading, "text": f"{heading}\n\n{text}" if heading else text})
            body.clear()

    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        match = _HEADING.match(line)
        if match:
            flush()
            heading = match.group(1).strip()
        else:
            body.append(line)
    flush()
    return blocks


def _load() -> list[dict[str, Any]]:
    global _blocks
    if _blocks is None:
        loaded: list[dict[str, Any]] = []
        root = CORPUS_DIR.resolve()
        for path in sorted(root.rglob("*.md")):
            try:
                doc = path.relative_to(root.parent).as_posix()
            except ValueError:
                doc = path.name
            for index, block in enumerate(_parse_doc(path)):
                loaded.append({"doc": doc, "index": index, **block})
        _blocks = loaded
    return _blocks


def lookup(query: str | None, technique_id: str | None, limit: int) -> list[dict[str, Any]]:
    """Return the best-scoring corpus blocks for one query or one ATT&CK id."""
    blocks = _load()
    scored: list[tuple[int, str, int, dict[str, Any]]] = []

    if technique_id:
        needle = technique_id.lower()
        for block in blocks:
            if needle in block["text"].lower():
                scored.append((1, block["doc"], block["index"], block))
    else:
        terms = {term for term in _TERM.split((query or "").lower()) if term}
        if not terms:
            return []
        for block in blocks:
            lowered = block["text"].lower()
            score = sum(1 for term in terms if term in lowered)
            if score:
                scored.append((score, block["doc"], block["index"], block))

    scored.sort(key=lambda item: (-item[0], item[1], item[2]))
    return [
        {
            "doc": block["doc"],
            "heading": block["heading"],
            "text": block["text"][:MAX_TEXT],
            "score": score,
        }
        for score, _doc, _index, block in scored[:limit]
    ]
