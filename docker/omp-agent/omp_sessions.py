"""omp -> Hermes session adapter (PURE STDLIB).

omp stores one JSONL transcript per session at
``<sessions_root>/<cwd-slug>/<ISO>_<uuid>.jsonl``. The web GUI's ingestor speaks the
Hermes session API shape (``{"data": [meta...]}`` and numeric-epoch messages), so this
module exposes the same information from the files on disk:

    store = OmpSessionStore(Path(os.environ["OMP_HOME"]) / "sessions")
    store.list_sessions(limit=50)        # Hermes session metas
    store.messages(sid, order="latest")  # Hermes-shaped messages (tail page)
    store.find(sid)                      # one meta or None

Only the ``session``, ``title``/``title_change`` and ``message`` record types are used;
everything else (``custom``, ``model_usage``, ``thinking_level_change``, ...) is ignored.
Message ids are positive integers (the console store keys on ``int``) and stay stable
for the same source record, so re-parsing a transcript is idempotent.
Session content is UNTRUSTED DATA: it is only parsed and transported, never executed.

Session ids are resolved through the directory scan only; a caller-supplied id never
becomes a path component, so ``../`` traversal cannot select a file.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

# Charset of ids that may be resolved (omp ids are UUIDs; file names carry ISO stamps).
_SAFE_ID = re.compile(r"^[A-Za-z0-9._:-]+$")

# stopReason values that mean "the assistant finished its turn" (no further tool call).
# omp also emits toolUse, aborted, error and length, which are not terminal completions.
_TERMINAL_STOP_REASONS = frozenset({"stop", "endTurn", "end_turn"})

_MESSAGE_ROLES = ("user", "assistant", "toolResult")
_IMAGE_PART_TYPES = ("image", "image_url", "input_image")

# How many unchanged transcripts keep their parsed message rows in memory.
_ROWS_CACHE_MAX = 8


def _hashed_id(value: str) -> int:
    """Positive integer from a stable hash of ``value`` (never 0)."""
    digest = hashlib.sha1(value.encode("utf-8")).hexdigest()[:15]
    return int(digest, 16) or 1


def _epoch(value: Any) -> float | None:
    """Epoch seconds from an ISO-8601 string or a numeric timestamp, else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if number > 1e12:  # milliseconds (omp's inner message.timestamp uses ms)
            number /= 1000.0
        return number
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            pass
        try:
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            stamp = datetime.fromisoformat(text)
        except ValueError:
            return None
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.timestamp()
    return None


def _join_text(content: Any) -> str:
    """Plain text of a message ``content`` (str or list of parts)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict):
                if part.get("type") == "text" and isinstance(part.get("text"), str):
                    parts.append(part["text"])
                elif part.get("type") in _IMAGE_PART_TYPES:
                    parts.append("[image]")
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(parts)
    return ""


def _join_thinking(content: Any) -> str | None:
    """Joined ``thinking`` parts of an assistant message, or None."""
    if not isinstance(content, list):
        return None
    parts: list[str] = []
    for part in content:
        if isinstance(part, dict) and part.get("type") == "thinking":
            thought = part.get("thinking")
            if isinstance(thought, str) and thought:
                parts.append(thought)
    return "\n".join(parts) if parts else None


def _tool_calls(content: Any, message_id: int | str) -> list[dict[str, Any]]:
    """Hermes/OpenAI-shaped tool calls from the ``toolCall`` parts of one message."""
    if not isinstance(content, list):
        return []
    calls: list[dict[str, Any]] = []
    for index, part in enumerate(content):
        if not isinstance(part, dict) or part.get("type") != "toolCall":
            continue
        call_id = part.get("id")
        if not isinstance(call_id, str) or not call_id:
            call_id = "%s:c%d" % (message_id, index)
        raw_args = part.get("arguments")
        if isinstance(raw_args, str):
            arguments = raw_args
        else:
            try:
                arguments = json.dumps(raw_args if raw_args is not None else {})
            except (TypeError, ValueError):
                arguments = json.dumps({})
        calls.append({
            "id": call_id,
            "type": "function",
            "function": {"name": str(part.get("name") or ""), "arguments": arguments},
        })
    return calls


def _records(path: Path) -> Iterator[tuple[int, dict[str, Any]]]:
    """(line number, record) pairs; malformed lines and non-objects are skipped."""
    try:
        handle = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return
    with handle:
        for line_no, line in enumerate(handle):
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except (ValueError, TypeError):
                continue
            if isinstance(record, dict):
                yield line_no, record


def _message_timestamp(record: dict[str, Any], message: dict[str, Any]) -> float:
    for source in (record.get("timestamp"), message.get("timestamp")):
        stamp = _epoch(source)
        if stamp is not None:
            return stamp
    return 0.0


def _message_id(record: dict[str, Any], message: dict[str, Any],
                session_id: str, line_no: int) -> int:
    """Positive integer id for one message, stable for the same source record.

    The console store keys messages through ``int(id)`` and drops anything else, so
    omp's short hex runtime ids are converted from base 16; other ids are hashed.
    """
    for source in (record.get("id"), message.get("id")):
        if isinstance(source, bool):
            continue
        if isinstance(source, int):
            if source > 0:
                return source
            continue
        if not isinstance(source, str) or not source:
            continue
        try:
            number = int(source, 16)
        except ValueError:
            return _hashed_id(source)
        return number if number > 0 else _hashed_id(source)
    # Stable within an unchanged transcript: the line number does not move.
    return _hashed_id("%s:l%d" % (session_id, line_no))


def _map_message(record: dict[str, Any], message: dict[str, Any],
                 session_id: str, line_no: int) -> dict[str, Any] | None:
    """One omp message -> one Hermes-shaped message, or None if unusable."""
    role = message.get("role")
    if role not in _MESSAGE_ROLES:
        return None
    message_id = _message_id(record, message, session_id, line_no)
    stamp = _message_timestamp(record, message)
    content = message.get("content")
    if role == "user":
        return {
            "id": message_id,
            "timestamp": stamp,
            "role": "user",
            "content": _join_text(content),
        }
    if role == "assistant":
        mapped: dict[str, Any] = {
            "id": message_id,
            "timestamp": stamp,
            "role": "assistant",
            "content": _join_text(content),
            "reasoning": _join_thinking(content),
        }
        calls = _tool_calls(content, message_id)
        if calls:
            mapped["tool_calls"] = calls
        return mapped
    return {
        "id": message_id,
        "timestamp": stamp,
        "role": "tool",
        "tool_name": str(message.get("toolName") or ""),
        "tool_call_id": str(message.get("toolCallId") or ""),
        "content": _join_text(content),
    }


class OmpSessionStore:
    """Read-only adapter over a directory of omp session transcripts.

    ``list_sessions`` and ``find`` return Hermes session metas; ``messages`` returns
    Hermes-shaped messages with numeric epoch timestamps.
    """

    def __init__(self, sessions_root: Path) -> None:
        self.sessions_root = Path(sessions_root)
        self._cache_signature: tuple[tuple[str, int, int], ...] | None = None
        self._cache_metas: list[dict[str, Any]] = []
        self._cache_index: dict[str, Path] = {}
        self._cache_ids: dict[Path, str] = {}
        # One parsed meta per file, reused while that file is unchanged.
        self._meta_cache: dict[str, tuple[int, int, dict[str, Any] | None]] = {}
        # Parsed message rows per file, reused while the file is unchanged (LRU bound).
        self._rows_cache: dict[str, tuple[int, int, list[dict[str, Any]]]] = {}

    # -- discovery ---------------------------------------------------------

    def _entries(self) -> list[tuple[Path, int, int]]:
        """(path, mtime_ns, size) of every transcript, in deterministic order."""
        root = self.sessions_root
        if not root.is_dir():
            return []
        entries: list[tuple[Path, int, int]] = []
        for path in sorted(root.rglob("*.jsonl")):
            try:
                stat = path.stat()
            except OSError:
                continue
            if not path.is_file():
                continue
            entries.append((path, stat.st_mtime_ns, stat.st_size))
        return entries

    def _load(self) -> tuple[list[dict[str, Any]], dict[str, Path]]:
        """All session metas plus id -> file index.

        Metas are cached per file: only transcripts whose size or mtime moved are
        parsed again, so appending to one active session does not reparse the rest.
        """
        entries = self._entries()
        signature = tuple((str(path), mtime, size) for path, mtime, size in entries)
        if signature == self._cache_signature:
            return self._cache_metas, self._cache_index

        metas: list[dict[str, Any]] = []
        index: dict[str, Path] = {}
        ids: dict[Path, str] = {}
        seen: set[str] = set()
        for path, mtime, size in entries:
            key = str(path)
            seen.add(key)
            cached = self._meta_cache.get(key)
            if cached is not None and cached[0] == mtime and cached[1] == size:
                meta = cached[2]
            else:
                meta = self._meta(path)
                self._meta_cache[key] = (mtime, size, meta)
            if meta is None:
                continue
            index.setdefault(meta["id"], path)
            ids.setdefault(path, meta["id"])
            metas.append(meta)
        if len(self._meta_cache) > len(seen):
            for stale in [key for key in self._meta_cache if key not in seen]:
                del self._meta_cache[stale]

        self._cache_signature = signature
        self._cache_metas = metas
        self._cache_index = index
        self._cache_ids = ids
        return metas, index

    def _resolve(self, session_id: str) -> Path | None:
        """File for a session id (exact id, file stem or trailing uuid), else None."""
        if not isinstance(session_id, str) or not _SAFE_ID.match(session_id):
            return None
        # Fast path: ids already seen need no directory walk.
        path = self._cache_index.get(session_id)
        if path is not None:
            return path
        _, index = self._load()
        path = index.get(session_id)
        if path is not None:
            return path
        # The same id is safe to compare against file names (no path is built from it).
        for candidate in self._entries():
            stem = candidate[0].stem
            if stem == session_id or stem.endswith("_" + session_id):
                return candidate[0]
        return None

    # -- metadata ----------------------------------------------------------

    def _meta(self, path: Path) -> dict[str, Any] | None:
        session: dict[str, Any] | None = None
        title = ""
        message_count = 0
        tool_call_count = 0
        last_active: float | None = None
        last_assistant: tuple[float, Any] | None = None
        parent_id: str | None = None
        first_message_seen = False
        model: str | None = None
        provider: str | None = None
        input_tokens = 0
        output_tokens = 0
        cost_total = 0.0

        for _, record in _records(path):
            kind = record.get("type")
            if kind == "session":
                if session is None:
                    session = record
                continue
            if kind in ("title", "title_change"):
                value = record.get("title")
                if isinstance(value, str):
                    title = value
                continue
            if kind == "model_change":
                if isinstance(record.get("model"), str):
                    model = record["model"]
                if isinstance(record.get("provider"), str):
                    provider = record["provider"]
                continue
            if kind == "model_usage":
                if isinstance(record.get("model"), str):
                    model = record["model"]
                if isinstance(record.get("provider"), str):
                    provider = record["provider"]
                usage = record.get("usage") if isinstance(record.get("usage"), dict) else {}
                try:
                    input_tokens += int(usage.get("input") or 0)
                    output_tokens += int(usage.get("output") or 0)
                    cost = usage.get("cost") if isinstance(usage.get("cost"), dict) else {}
                    cost_total += float(cost.get("total") or 0)
                except (TypeError, ValueError):
                    pass
                continue
            if kind != "message":
                continue
            message = record.get("message")
            if not isinstance(message, dict):
                continue
            role = message.get("role")
            if role not in _MESSAGE_ROLES:
                continue
            if not first_message_seen:
                first_message_seen = True
                parent = record.get("parentId")
                parent_id = parent if isinstance(parent, str) and parent else None
            stamp = _message_timestamp(record, message)
            if last_active is None or stamp > last_active:
                last_active = stamp
            message_count += 1
            content = message.get("content")
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "toolCall":
                        tool_call_count += 1
            if role == "assistant":
                last_assistant = (stamp, message.get("stopReason"))

        if session is None:
            return None
        session_id = session.get("id")
        if not isinstance(session_id, str) or not session_id:
            return None

        created_at = _epoch(session.get("timestamp"))
        if created_at is None:
            try:
                created_at = path.stat().st_mtime
            except OSError:
                created_at = 0.0
        if last_active is None:
            last_active = created_at

        ended_at: float | None = None
        if last_assistant is not None:
            stamp, stop_reason = last_assistant
            if isinstance(stop_reason, str) and stop_reason in _TERMINAL_STOP_REASONS:
                ended_at = stamp

        cwd = str(session.get("cwd") or "")
        qualified = "%s/%s" % (provider, model) if provider and model else (model or "")
        return {
            "id": session_id,
            "title": title,
            "cwd": cwd,
            "workspace": cwd,
            "source": "omp",
            "model": qualified,
            "created_at": float(created_at),
            "started_at": float(created_at),
            "last_active": float(last_active),
            "ended_at": ended_at,
            "message_count": message_count,
            "tool_call_count": tool_call_count,
            "parent_id": parent_id,
            "input_tokens": input_tokens or None,
            "output_tokens": output_tokens or None,
            "cost_usd": round(cost_total, 6) if cost_total else None,
        }

    # -- public API --------------------------------------------------------

    def list_sessions(self, limit: int = 50, include_children: bool = True) -> list[dict[str, Any]]:
        """Session metas, most recently active first.

        ``include_children`` is accepted for Hermes API compatibility: omp sessions are
        independent files, so every session is listed regardless of its parent.
        """
        del include_children  # all sessions are independent transcripts
        metas, _ = self._load()
        ordered = sorted(metas, key=lambda meta: (-meta["last_active"], meta["id"]))
        if limit is None:
            return ordered
        if limit <= 0:
            return []
        return ordered[:int(limit)]

    def find(self, session_id: str) -> dict[str, Any] | None:
        """Meta of one session, or None when the id is unknown."""
        path = self._resolve(session_id)
        if path is None:
            return None
        return self._meta(path)

    def _parse_messages(self, path: Path, session_id: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for line_no, record in _records(path):
            if record.get("type") != "message":
                continue
            message = record.get("message")
            if not isinstance(message, dict):
                continue
            mapped = _map_message(record, message, session_id, line_no)
            if mapped is not None:
                rows.append(mapped)
        return rows

    def _rows(self, path: Path) -> list[dict[str, Any]]:
        """Parsed rows of one transcript, reused while its size and mtime are unchanged."""
        try:
            stat = path.stat()
        except OSError:
            return []
        key = str(path)
        cached = self._rows_cache.get(key)
        if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
            self._rows_cache.pop(key)
            self._rows_cache[key] = cached  # refresh LRU position
            return cached[2]
        session_id = self._cache_ids.get(path)
        if not session_id:
            session_id = path.stem.rsplit("_", 1)[-1]
        rows = self._parse_messages(path, session_id)
        self._rows_cache.pop(key, None)
        self._rows_cache[key] = (stat.st_mtime_ns, stat.st_size, rows)
        while len(self._rows_cache) > _ROWS_CACHE_MAX:
            self._rows_cache.pop(next(iter(self._rows_cache)))
        return rows

    def messages(self, session_id: str, order: str = "oldest", offset: int = 0,
                 limit: int = 100) -> list[dict[str, Any]]:
        """Hermes-shaped messages in a page.

        ``order="oldest"`` pages forward from ``offset``. ``order="latest"`` pages from
        the end of the transcript (``offset`` counted backwards); both return the page
        sorted oldest -> newest, so the same limit keeps the same tail.
        """
        if order not in ("oldest", "latest"):
            raise ValueError("order must be 'oldest' or 'latest'")
        start_offset = max(int(offset), 0)
        page_size = max(int(limit), 0)
        if page_size == 0:
            return []
        path = self._resolve(session_id)
        if path is None:
            return []
        rows = self._rows(path)

        if order == "latest":
            end = max(len(rows) - start_offset, 0)
            start = max(end - page_size, 0)
            return rows[start:end]
        return rows[start_offset:start_offset + page_size]
