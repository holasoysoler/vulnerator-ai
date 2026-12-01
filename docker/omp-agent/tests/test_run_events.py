"""Tests for the run event buffer (``docker/omp-agent/run_events.py``).

Stdlib + asyncio only: they do not import ``server.py`` (FastAPI), following the same
pattern as the other suite-free components. Run from the repository root with::

    python3 -m pytest docker/omp-agent/tests -q
"""

from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from run_events import TERMINAL_EVENT, EventBuffer  # noqa: E402


async def _collect(buffer: EventBuffer, after_seq: int, is_completed=lambda: True):
    """Every event the consumer receives, guarding the loop against a missing terminal."""
    out = []
    async for event in buffer.wait_events(after_seq, is_completed):
        out.append(event)
        if len(out) >= 100:
            break
    return out


class EventBufferTerminalTest(unittest.TestCase):
    def test_terminal_event_survives_the_cap(self):
        async def scenario():
            buffer = EventBuffer("run_1", max_events=3)
            for index in range(5):
                await buffer.emit("agent.message", text=str(index))
            stored_before_terminal = len(buffer.events)
            await buffer.emit(TERMINAL_EVENT, status="completed")
            return buffer, stored_before_terminal, await _collect(buffer, 0)

        buffer, stored_before_terminal, events = asyncio.run(scenario())
        self.assertEqual(stored_before_terminal, 3)
        self.assertEqual(len(buffer.events), 4)
        self.assertEqual(
            [event["event"] for event in events],
            ["agent.message", "agent.message", "agent.message", TERMINAL_EVENT],
        )
        self.assertEqual(sum(1 for e in events if e["event"] == TERMINAL_EVENT), 1)

    def test_caught_up_consumer_still_receives_the_terminal(self):
        async def scenario():
            buffer = EventBuffer("run_2", max_events=2)
            await buffer.emit("agent.message", text="only")
            await buffer.emit(TERMINAL_EVENT, status="completed")
            # The consumer already consumed the whole log, terminal included.
            return await _collect(buffer, after_seq=2)

        events = asyncio.run(scenario())
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event"], TERMINAL_EVENT)
        self.assertGreater(events[0]["seq"], 2)

    def test_second_consumer_gets_exactly_one_terminal(self):
        async def scenario():
            buffer = EventBuffer("run_3", max_events=10)
            await buffer.emit("agent.message", text="a")
            terminal = await buffer.emit(TERMINAL_EVENT, status="completed")
            return terminal, await _collect(buffer, after_seq=0)

        terminal, events = asyncio.run(scenario())
        self.assertEqual(events[-1]["seq"], terminal["seq"])
        self.assertEqual([e["event"] for e in events], ["agent.message", TERMINAL_EVENT])

    def test_crash_path_synthesizes_the_terminal(self):
        async def scenario():
            buffer = EventBuffer("run_4")
            await buffer.emit("agent.message", text="a")
            # No terminal was ever stored (the run crashed before its finally block).
            return await _collect(buffer, after_seq=0)

        events = asyncio.run(scenario())
        self.assertEqual([e["event"] for e in events], ["agent.message", TERMINAL_EVENT])

    def test_order_and_seq_are_unchanged_below_the_cap(self):
        async def scenario():
            buffer = EventBuffer("run_5", max_events=100)
            for index in range(3):
                await buffer.emit("agent.thought", text=str(index))
            await buffer.emit(TERMINAL_EVENT, status="completed")
            return await _collect(buffer, after_seq=0)

        events = asyncio.run(scenario())
        self.assertEqual([e["seq"] for e in events], [1, 2, 3, 4])
        self.assertEqual([e["event"] for e in events], ["agent.thought"] * 3 + [TERMINAL_EVENT])

    def test_waiting_consumer_is_woken_by_a_new_event(self):
        async def scenario():
            buffer = EventBuffer("run_6")
            consumer = asyncio.create_task(_collect(buffer, after_seq=0, is_completed=lambda: False))
            await asyncio.sleep(0.05)
            await buffer.emit("agent.message", text="late")
            await buffer.emit(TERMINAL_EVENT, status="completed")
            return await asyncio.wait_for(consumer, timeout=5)

        events = asyncio.run(scenario())
        self.assertEqual([e["event"] for e in events], ["agent.message", TERMINAL_EVENT])


if __name__ == "__main__":
    unittest.main()
