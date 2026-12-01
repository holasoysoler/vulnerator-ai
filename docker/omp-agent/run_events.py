"""Run event stream for the omp bridge (STDLIB + asyncio only).

Lives apart from ``server.py`` (which imports FastAPI) so the buffering and terminal
contract can be tested without the HTTP stack, the same discipline as
``docker/kali/scope_guard.py`` next to ``kali_mcp_server.py``.

Contract: a consumer sees every stored event with ``seq > after_seq`` in order and the
stream ALWAYS ends on exactly one ``run.completed`` event. The terminal event has its own
slot, so the per-run event cap can never drop it.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Callable

TERMINAL_EVENT = "run.completed"
DEFAULT_MAX_EVENTS = 20000
WAIT_TIMEOUT_S = 15.0


def _now_iso() -> str:
    """Timestamp ISO-8601 en UTC (sufijo 'Z') — same style as ``server._now``."""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class EventBuffer:
    """Event log of one run: append with a cap, read incrementally, wait for new ones.

    Single-threaded by construction (one asyncio event loop per server process), so the
    counters need no lock beyond the condition used to wake readers.
    """

    def __init__(self, run_id: str, max_events: int = DEFAULT_MAX_EVENTS) -> None:
        self.run_id = run_id
        self.max_events = max_events
        self.events: list[dict[str, Any]] = []
        self._seq = 0
        self._terminal: dict[str, Any] | None = None
        self._cond = asyncio.Condition()

    async def emit(self, event: str, **fields: Any) -> dict[str, Any] | None:
        """Append one event and wake the readers. Returns the stored payload or ``None``.

        Non-terminal events are dropped once ``max_events`` is reached (memory bound).
        The terminal event is ALWAYS stored, even past the cap: a stream that cannot
        signal completion would leave its consumers paging without an end.
        """
        is_terminal = event == TERMINAL_EVENT
        if not is_terminal and len(self.events) >= self.max_events:
            return None
        self._seq += 1
        payload = {
            "seq": self._seq,
            "event": event,
            "run_id": self.run_id,
            "timestamp": _now_iso(),
            **fields,
        }
        self.events.append(payload)
        if is_terminal:
            self._terminal = payload
        async with self._cond:
            self._cond.notify_all()
        return payload

    async def wait_events(
        self, after_seq: int, is_completed: Callable[[], bool]
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield events with ``seq > after_seq``, waiting for new ones, until terminal.

        Exactly one ``run.completed`` is yielded per consumer: the stored terminal when it
        is ahead of the cursor, otherwise a synthesized one (crash path, or a consumer
        that resumes at/after the terminal).
        """
        index = 0
        delivered_seq = after_seq
        saw_terminal = False
        while True:
            while index < len(self.events):
                event = self.events[index]
                index += 1
                if event["seq"] <= delivered_seq:
                    continue
                delivered_seq = event["seq"]
                if event["event"] == TERMINAL_EVENT:
                    saw_terminal = True
                yield event
                if saw_terminal:
                    return
            if is_completed():
                if not saw_terminal:
                    yield {
                        "seq": max(delivered_seq, self._seq) + 1,
                        "event": TERMINAL_EVENT,
                        "run_id": self.run_id,
                        "timestamp": _now_iso(),
                    }
                return
            async with self._cond:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._cond.wait(), timeout=WAIT_TIMEOUT_S)
