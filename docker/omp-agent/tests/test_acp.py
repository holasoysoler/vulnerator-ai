"""Tests for the ACP stdio client (``docker/omp-agent/acp.py``).

The child agent is a fake process written at test time: it speaks the same
line-delimited JSON-RPC protocol as ``omp acp`` but needs no model, no network
and no real omp binary. Run from the repository root with::

    python3 -m unittest discover -s docker/omp-agent/tests -p 'test_acp.py'
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from acp import (  # noqa: E402
    LOCAL_ERROR_CODE,
    STDERR_MAXLEN,
    AcpClient,
    AcpError,
)

FAKE_AGENT = r'''"""Fake ACP agent used by test_acp.py (line-delimited JSON-RPC on stdio)."""

import asyncio
import json
import os
import sys

LOG_PATH = sys.argv[1]
STATE = {"active": [], "cancel_events": {}}
PENDING = set()


def log(**entry):
    with open(LOG_PATH, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")


def emit(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def emit_result(request_id, result):
    emit({"jsonrpc": "2.0", "id": request_id, "result": result})


def emit_error(request_id, code, message, data=None):
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    emit({"jsonrpc": "2.0", "id": request_id, "error": error})


def emit_update(session_id, text):
    emit(
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": session_id,
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": text},
                },
            },
        }
    )


async def handle_prompt(message):
    request_id = message["id"]
    params = message["params"]
    session_id = params["sessionId"]
    text = "".join(
        part.get("text", "")
        for part in params.get("prompt", [])
        if part.get("type") == "text"
    )
    log(event="prompt_start", text=text, concurrent=bool(STATE["active"]))
    STATE["active"].append(text)
    try:
        if text == "slow":
            emit_update(session_id, "slow-start")
            await asyncio.sleep(0.4)
            emit_update(session_id, "slow-end")
            emit_result(
                request_id, {"stopReason": "end_turn", "usage": {"totalTokens": 2}}
            )
        elif text == "waitforcancel":
            event = STATE["cancel_events"].get(session_id)
            if event is None:
                event = asyncio.Event()
                STATE["cancel_events"][session_id] = event
            emit_update(session_id, "waiting")
            await event.wait()
            emit_result(request_id, {"stopReason": "cancelled", "usage": {}})
        elif text == "error":
            emit_error(
                request_id,
                -32603,
                "Internal error",
                {"details": "prompt rejected"},
            )
        else:
            for chunk in ("a", "b", "c"):
                emit_update(session_id, chunk)
            emit_result(
                request_id,
                {
                    "stopReason": "end_turn",
                    "usage": {"inputTokens": 1, "outputTokens": 2},
                },
            )
    finally:
        STATE["active"].remove(text)
        log(event="prompt_end", text=text)


async def main():
    loop = asyncio.get_running_loop()
    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:
            return
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        method = message.get("method")
        request_id = message.get("id")
        if method is not None and request_id is None:
            log(event="notification", method=method, params=message.get("params"))
            if method == "session/cancel":
                session_id = (message.get("params") or {}).get("sessionId")
                event = STATE["cancel_events"].get(session_id)
                if event is not None:
                    event.set()
            continue
        log(event="request", method=method, params=message.get("params"))
        if method == "initialize":
            emit_result(
                request_id,
                {"protocolVersion": 1, "agentCapabilities": {"loadSession": False}},
            )
        elif method == "session/new":
            emit_result(request_id, {"sessionId": "fake-session"})
        elif method == "session/prompt":
            task = asyncio.ensure_future(handle_prompt(message))
            PENDING.add(task)
            task.add_done_callback(PENDING.discard)
        elif method == "stderr_flood":
            for index in range(500):
                sys.stderr.write("err-%03d\n" % index)
            sys.stderr.flush()
            emit_result(request_id, {"ok": True})
        elif method in ("hang1", "hang2"):
            pass
        elif method == "die":
            log(event="die")
            os._exit(0)
        elif method == "bogus/method":
            emit_error(
                request_id,
                -32603,
                "Internal error",
                {"details": "Unknown ACP ext method: bogus/method"},
            )
        else:
            emit_error(
                request_id,
                -32601,
                "Method not found",
                {"details": "Unknown ACP ext method: %s" % method},
            )


asyncio.run(main())
'''


class AcpClientTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.log_path = self.root / "agent.log"
        self.script_path = self.root / "fake_agent.py"
        self.script_path.write_text(FAKE_AGENT, encoding="utf-8")

    def _client(self, request_timeout: float = 5.0) -> AcpClient:
        return AcpClient(
            [sys.executable, str(self.script_path), str(self.log_path)],
            cwd=str(self.root),
            request_timeout=request_timeout,
        )

    @asynccontextmanager
    async def _running(self, request_timeout: float = 5.0):
        client = self._client(request_timeout)
        try:
            await client.start()
            yield client
        finally:
            await client.close()

    def _entries(self) -> list[dict]:
        if not self.log_path.exists():
            return []
        return [
            json.loads(line)
            for line in self.log_path.read_text(encoding="utf-8").splitlines()
            if line
        ]

    async def _wait_for(self, predicate, timeout: float = 5.0) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if predicate():
                return
            await asyncio.sleep(0.01)
        self.fail("condition not met within %.1fs" % timeout)

    # ------------------------------------------------------------------ start

    def test_start_runs_initialize_handshake(self) -> None:
        async def scenario() -> None:
            client = self._client()
            try:
                result = await client.start()
            finally:
                await client.close()
            self.assertEqual(result["protocolVersion"], 1)
            calls = [e for e in self._entries() if e.get("method") == "initialize"]
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["params"]["protocolVersion"], 1)
            self.assertEqual(calls[0]["params"]["clientCapabilities"], {})

        asyncio.run(scenario())

    def test_close_is_idempotent_and_blocks_requests(self) -> None:
        async def scenario() -> None:
            client = self._client()
            await client.start()
            await client.close()
            await client.close()
            with self.assertRaises(AcpError) as caught:
                await client.request("initialize", {})
            self.assertIn("not running", str(caught.exception))
            with self.assertRaises(AcpError):
                await client.start()

        asyncio.run(scenario())

    # ------------------------------------------------------------ session/new

    def test_new_session_passes_cwd_and_mcp_servers(self) -> None:
        async def scenario() -> None:
            async with self._running() as client:
                self.assertEqual(await client.new_session(), "fake-session")
                self.assertEqual(
                    await client.new_session(
                        cwd="/tmp/other", mcp_servers=[{"name": "fake"}]
                    ),
                    "fake-session",
                )

        asyncio.run(scenario())
        calls = [e for e in self._entries() if e.get("method") == "session/new"]
        self.assertEqual(len(calls), 2)
        self.assertEqual(
            calls[0]["params"], {"cwd": str(self.root), "mcpServers": []}
        )
        self.assertEqual(
            calls[1]["params"],
            {"cwd": "/tmp/other", "mcpServers": [{"name": "fake"}]},
        )

    # ----------------------------------------------------------------- prompt

    def test_prompt_delivers_ordered_updates(self) -> None:
        async def scenario() -> None:
            async with self._running() as client:
                session_id = await client.new_session()
                updates: list[dict] = []

                async def on_update(update: dict) -> None:
                    updates.append(update)

                result = await client.prompt(session_id, "hello", on_update)
                self.assertEqual(
                    [update["content"]["text"] for update in updates],
                    ["a", "b", "c"],
                )
                self.assertEqual(
                    {update["sessionUpdate"] for update in updates},
                    {"agent_message_chunk"},
                )
                self.assertEqual(result["stopReason"], "end_turn")
                self.assertEqual(
                    result["usage"], {"inputTokens": 1, "outputTokens": 2}
                )
                self.assertEqual(client.notifications().qsize(), len(updates))

        asyncio.run(scenario())

    def test_concurrent_prompts_are_serialized(self) -> None:
        async def scenario() -> None:
            async with self._running() as client:
                session_id = await client.new_session()
                updates: list[dict] = []

                async def on_update(update: dict) -> None:
                    updates.append(update)

                first = asyncio.create_task(
                    client.prompt(session_id, "slow", on_update)
                )
                await self._wait_for(
                    lambda: any(
                        entry.get("event") == "prompt_start"
                        and entry.get("text") == "slow"
                        for entry in self._entries()
                    )
                )
                second = asyncio.create_task(
                    client.prompt(session_id, "second", on_update)
                )
                first_result = await asyncio.wait_for(first, 5.0)
                second_result = await asyncio.wait_for(second, 5.0)
                self.assertEqual(first_result["stopReason"], "end_turn")
                self.assertEqual(second_result["stopReason"], "end_turn")
                self.assertEqual(
                    [update["content"]["text"] for update in updates],
                    ["slow-start", "slow-end", "a", "b", "c"],
                )

        asyncio.run(scenario())
        starts = [e for e in self._entries() if e.get("event") == "prompt_start"]
        self.assertEqual([entry["text"] for entry in starts], ["slow", "second"])
        self.assertFalse(any(entry["concurrent"] for entry in starts))

    def test_cancel_ends_the_running_prompt(self) -> None:
        async def scenario() -> None:
            async with self._running() as client:
                session_id = await client.new_session()

                async def on_update(update: dict) -> None:
                    return None

                turn = asyncio.create_task(
                    client.prompt(session_id, "waitforcancel", on_update)
                )
                await self._wait_for(
                    lambda: any(
                        entry.get("event") == "prompt_start"
                        and entry.get("text") == "waitforcancel"
                        for entry in self._entries()
                    )
                )
                cancelled = await client.cancel(session_id)
                self.assertEqual(
                    cancelled, {"sessionId": session_id, "cancelled": True}
                )
                result = await asyncio.wait_for(turn, 5.0)
                self.assertEqual(result["stopReason"], "cancelled")

        asyncio.run(scenario())
        notifications = [
            entry
            for entry in self._entries()
            if entry.get("event") == "notification"
            and entry.get("method") == "session/cancel"
        ]
        self.assertEqual(len(notifications), 1)

    def test_prompt_error_surfaces_as_acp_error(self) -> None:
        async def scenario() -> None:
            async with self._running() as client:
                session_id = await client.new_session()
                with self.assertRaises(AcpError) as caught:
                    await client.prompt(session_id, "error")
                self.assertEqual(caught.exception.code, -32603)
                self.assertEqual(
                    caught.exception.data, {"details": "prompt rejected"}
                )

        asyncio.run(scenario())

    # ----------------------------------------------------------------- errors

    def test_unknown_method_raises_acp_error(self) -> None:
        async def scenario() -> None:
            async with self._running() as client:
                with self.assertRaises(AcpError) as caught:
                    await client.request("bogus/method", {})
                self.assertEqual(caught.exception.code, -32603)
                self.assertIn("bogus/method", str(caught.exception))
                # The reader loop must survive an unknown-method error.
                self.assertEqual(await client.new_session(), "fake-session")

        asyncio.run(scenario())

    def test_request_timeout_raises_acp_error(self) -> None:
        async def scenario() -> None:
            async with self._running(request_timeout=0.2) as client:
                with self.assertRaises(AcpError) as caught:
                    await client.request("hang1")
                self.assertEqual(caught.exception.code, LOCAL_ERROR_CODE)
                self.assertIn("timed out", str(caught.exception))

        asyncio.run(scenario())

    def test_eof_rejects_pending_requests(self) -> None:
        async def scenario() -> None:
            async with self._running() as client:
                hung_one = asyncio.create_task(client.request("hang1"))
                hung_two = asyncio.create_task(client.request("hang2"))
                await asyncio.sleep(0.05)
                with self.assertRaises(AcpError):
                    await client.request("die")
                results = await asyncio.gather(
                    hung_one, hung_two, return_exceptions=True
                )
                for result in results:
                    self.assertIsInstance(result, AcpError)
                    self.assertIn("closed", str(result))

        asyncio.run(scenario())

    # --------------------------------------------------------------- stderr

    def test_stderr_is_drained_and_bounded(self) -> None:
        async def scenario() -> None:
            async with self._running() as client:
                await client.request("stderr_flood")
                await self._wait_for(
                    lambda: client.stderr_tail(1) == ["err-499"]
                )
                tail = client.stderr_tail(STDERR_MAXLEN * 5)
                self.assertEqual(len(tail), STDERR_MAXLEN)
                self.assertEqual(tail[-1], "err-499")
                self.assertNotIn("err-000", tail)
                self.assertEqual(
                    client.stderr_tail(3), ["err-497", "err-498", "err-499"]
                )
                self.assertEqual(client.stderr_tail(0), [])

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
