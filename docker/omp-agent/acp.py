"""Minimal asyncio client for the omp Agent Client Protocol (ACP) over stdio.

Protocol: Agent Client Protocol (JSON-RPC 2.0, one UTF-8 JSON object per line)
as implemented by ``omp acp`` 19.4.0. This module owns exactly ONE child
process, keeps a single reader task (stdout is protocol data only) and a
serialized writer, matches responses to pending requests by id, and routes
``session/update`` notifications to the callback of the prompt that owns the
session.

Standard error is diagnostics, never protocol: it is drained into a bounded
deque that ``stderr_tail`` exposes for troubleshooting. All non-response
messages (notifications and server-to-client requests) are also observed
through a bounded queue returned by ``notifications``; when that queue is full
the oldest entry is dropped so the reader can never stall.

Only the standard library is used.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import os
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

#: ACP protocol version sent in ``initialize`` (ACP 1 as spoken by omp 19.4.0).
PROTOCOL_VERSION = 1

#: Maximum number of stderr lines kept for diagnostics.
STDERR_MAXLEN = 200

#: Maximum number of observer notifications retained (oldest are dropped).
NOTIFICATION_QUEUE_MAXSIZE = 1024

#: JSON-RPC code used for transport failures detected by this client.
LOCAL_ERROR_CODE = -32000

#: Per-line read limit for the child's stdout/stderr pipes (1 MiB).
STREAM_LIMIT = 2**20


class AcpError(Exception):
    """A JSON-RPC error (or a transport failure represented as one).

    ``error`` keeps the decoded JSON-RPC error object; ``code`` and ``data``
    expose its ``code`` and ``data`` members for callers that need to branch.
    """

    def __init__(self, error: dict[str, Any]) -> None:
        self.error: dict[str, Any] = dict(error)
        self.code: Any = self.error.get("code")
        self.data: Any = self.error.get("data")
        message = str(self.error.get("message", "ACP error"))
        if self.code is not None:
            message = "%s: %s" % (self.code, message)
        if self.data is not None:
            message = "%s (%s)" % (message, self.data)
        super().__init__(message)


class AcpClient:
    """Owns one ``omp acp`` child process and speaks JSON-RPC 2.0 over stdio.

    ``command`` is the argv of the agent process and ``cwd`` its working
    directory; ``env`` entries are merged over the current environment.
    ``request_timeout`` is the default per-request wait in seconds.

    Lifecycle: ``await start()`` spawns the process and performs the ACP
    ``initialize`` handshake; ``await close()`` terminates it, safely and
    idempotently. Requests issued while the child is gone raise ``AcpError``.
    """

    def __init__(
        self,
        command: list[str],
        cwd: str,
        env: dict[str, str] | None = None,
        request_timeout: float = 60.0,
    ) -> None:
        if not command:
            raise ValueError("command must not be empty")
        if request_timeout <= 0:
            raise ValueError("request_timeout must be positive")
        self._command = list(command)
        self._cwd = cwd
        self._env = dict(env) if env is not None else None
        self._request_timeout = float(request_timeout)
        self._process: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._write_lock = asyncio.Lock()
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._next_id = itertools.count(1)
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._prompt_handlers: dict[
            str, Callable[[dict[str, Any]], Awaitable[None]]
        ] = {}
        self._stderr_lines: deque[str] = deque(maxlen=STDERR_MAXLEN)
        self._queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(
            maxsize=NOTIFICATION_QUEUE_MAXSIZE
        )
        self._started = False
        self._closed = False

    # ------------------------------------------------------------------ public

    async def start(self) -> dict[str, Any]:
        """Spawn the child and run the ACP ``initialize`` handshake.

        Returns the ``initialize`` result. On failure the child is torn down
        and the error re-raised.
        """
        if self._closed:
            raise AcpError(
                {"code": LOCAL_ERROR_CODE, "message": "ACP client is closed"}
            )
        if self._started:
            raise RuntimeError("ACP client already started")
        environment = os.environ.copy()
        if self._env is not None:
            environment.update(self._env)
        self._process = await asyncio.create_subprocess_exec(  # nosec B603
            *self._command,
            cwd=self._cwd,
            env=environment,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=STREAM_LIMIT,
        )
        self._started = True
        self._reader_task = asyncio.create_task(self._read_loop(), name="acp-reader")
        self._stderr_task = asyncio.create_task(
            self._stderr_loop(), name="acp-stderr"
        )
        try:
            return await self.request(
                "initialize",
                {"protocolVersion": PROTOCOL_VERSION, "clientCapabilities": {}},
            )
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        """Terminate the child, reap it and fail outstanding requests.

        Idempotent: later calls return immediately.
        """
        if self._closed:
            return
        self._closed = True
        self._fail_pending("ACP client closed")
        process = self._process
        if process is not None:
            if process.stdin is not None and not process.stdin.is_closing():
                with contextlib.suppress(Exception):
                    process.stdin.close()
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        process.kill()
                    with contextlib.suppress(Exception):
                        await process.wait()
        tasks = [
            task
            for task in (self._reader_task, self._stderr_task)
            if task is not None and not task.done()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send one JSON-RPC request and await its result.

        Low-level escape hatch used by the typed helpers below. A JSON-RPC
        error response (for example an unknown method) is raised as
        :class:`AcpError`.
        """
        self._require_process()
        request_id = next(self._next_id)
        future: asyncio.Future[dict[str, Any]] = (
            asyncio.get_running_loop().create_future()
        )
        self._pending[request_id] = future
        wait_seconds = self._request_timeout if timeout is None else timeout
        try:
            await self._write(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": method,
                    "params": params or {},
                }
            )
            return await asyncio.wait_for(future, wait_seconds)
        except asyncio.TimeoutError:
            raise AcpError(
                {
                    "code": LOCAL_ERROR_CODE,
                    "message": "request %r timed out after %gs"
                    % (method, wait_seconds),
                    "data": {"method": method},
                }
            ) from None
        finally:
            self._pending.pop(request_id, None)

    async def new_session(
        self,
        cwd: str | None = None,
        mcp_servers: list[dict[str, Any]] | None = None,
    ) -> str:
        """Create an ACP session (``session/new``) and return its id."""
        result = await self.request(
            "session/new",
            {
                "cwd": self._cwd if cwd is None else cwd,
                "mcpServers": list(mcp_servers or []),
            },
        )
        session_id = result.get("sessionId")
        if not isinstance(session_id, str) or not session_id:
            raise AcpError(
                {
                    "code": LOCAL_ERROR_CODE,
                    "message": "session/new returned no sessionId",
                    "data": result,
                }
            )
        return session_id

    async def prompt(
        self,
        session_id: str,
        text: str,
        on_update: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        """Run one ``session/prompt`` turn and return its result.

        Every ``session/update`` notification for ``session_id`` is awaited
        through ``on_update`` in arrival order before the next protocol line is
        handled. Prompts for the same session are serialized: a second caller
        waits for the first turn instead of cancelling it (ACP treats a
        concurrent ``session/prompt`` as a cancellation). ``on_update`` must not
        issue requests back into this client, as the reader is awaiting it.
        """
        lock = self._session_locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            if on_update is not None:
                self._prompt_handlers[session_id] = on_update
            else:
                self._prompt_handlers.pop(session_id, None)
            try:
                return await self.request(
                    "session/prompt",
                    {
                        "sessionId": session_id,
                        "prompt": [{"type": "text", "text": text}],
                    },
                )
            finally:
                self._prompt_handlers.pop(session_id, None)

    async def cancel(self, session_id: str) -> dict[str, Any]:
        """Ask the agent to cancel the running turn for ``session_id``.

        ACP carries this as a ``session/cancel`` notification; the pending
        ``session/prompt`` then resolves with ``stopReason == "cancelled"``.
        """
        await self._write(
            {
                "jsonrpc": "2.0",
                "method": "session/cancel",
                "params": {"sessionId": session_id},
            }
        )
        return {"sessionId": session_id, "cancelled": True}

    def notifications(self) -> asyncio.Queue[dict[str, Any]]:
        """Return the queue of every non-response message seen so far."""
        return self._queue

    def stderr_tail(self, n: int = 50) -> list[str]:
        """Return up to the last ``n`` stderr lines of the child."""
        if n <= 0:
            return []
        return list(self._stderr_lines)[-n:]

    # ---------------------------------------------------------------- helpers

    def _require_process(self) -> asyncio.subprocess.Process:
        if self._closed or self._process is None:
            raise AcpError(
                {"code": LOCAL_ERROR_CODE, "message": "ACP client is not running"}
            )
        return self._process

    async def _write(self, message: dict[str, Any]) -> None:
        process = self._require_process()
        if process.stdin is None:
            raise AcpError(
                {"code": LOCAL_ERROR_CODE, "message": "ACP stdin is unavailable"}
            )
        payload = json.dumps(
            message, ensure_ascii=False, separators=(",", ":")
        ) + "\n"
        async with self._write_lock:
            if process.stdin.is_closing():
                raise AcpError(
                    {"code": LOCAL_ERROR_CODE, "message": "ACP stdin is closed"}
                )
            try:
                process.stdin.write(payload.encode("utf-8"))
                await process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError) as exc:
                raise AcpError(
                    {
                        "code": LOCAL_ERROR_CODE,
                        "message": "failed to write to ACP child: %s" % exc,
                    }
                ) from exc

    async def _read_loop(self) -> None:
        process = self._process
        assert process is not None and process.stdout is not None
        try:
            while True:
                line = await process.stdout.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace").strip()
                if not text:
                    continue
                try:
                    message = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if isinstance(message, dict):
                    await self._dispatch(message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._stderr_lines.append("reader error: %s" % exc)
        finally:
            self._fail_pending("ACP connection closed (EOF)")

    async def _stderr_loop(self) -> None:
        process = self._process
        assert process is not None and process.stderr is not None
        try:
            while True:
                line = await process.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace").rstrip("\r\n")
                self._stderr_lines.append(text)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._stderr_lines.append("stderr reader error: %s" % exc)

    async def _dispatch(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        if isinstance(method, str):
            self._enqueue(message)
            if "id" in message:
                # Server-to-client request: this client implements none of
                # them, so answer with the JSON-RPC "method not found" error
                # instead of leaving the agent waiting.
                with contextlib.suppress(AcpError):
                    await self._write(
                        {
                            "jsonrpc": "2.0",
                            "id": message.get("id"),
                            "error": {
                                "code": -32601,
                                "message": "client method not supported: %s"
                                % method,
                            },
                        }
                    )
                return
            if method == "session/update":
                await self._dispatch_session_update(message)
            return
        request_id = message.get("id")
        if not isinstance(request_id, (int, str)):
            return
        future = self._pending.get(request_id)
        if future is None or future.done():
            return
        error = message.get("error")
        if isinstance(error, dict):
            future.set_exception(AcpError(error))
            return
        result = message.get("result")
        future.set_result(result if isinstance(result, dict) else {})

    async def _dispatch_session_update(self, message: dict[str, Any]) -> None:
        params = message.get("params")
        if not isinstance(params, dict):
            return
        session_id = params.get("sessionId")
        update = params.get("update")
        if not isinstance(session_id, str) or not isinstance(update, dict):
            return
        handler = self._prompt_handlers.get(session_id)
        if handler is None:
            return
        try:
            await handler(update)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # A buggy observer must not tear down the protocol reader.
            self._stderr_lines.append("session/update handler error: %s" % exc)

    def _enqueue(self, message: dict[str, Any]) -> None:
        if self._queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                self._queue.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            self._queue.put_nowait(message)

    def _fail_pending(self, message: str) -> None:
        for request_id, future in list(self._pending.items()):
            self._pending.pop(request_id, None)
            if not future.done():
                future.set_exception(
                    AcpError({"code": LOCAL_ERROR_CODE, "message": message})
                )
