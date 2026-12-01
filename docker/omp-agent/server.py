"""Hermes-shaped HTTP API over omp — the omp-agent bridge.

Consumers (unchanged): `vulnerator-mcp` (runs lifecycle + SSE) and `vulnerator-web`
(sessions feed). This module owns the run registry and the routes; the omp process is
driven over ACP by `acp.AcpClient`, and the session history is read from omp's own
JSONL storage by `omp_sessions.OmpSessionStore`.

Routes:
  GET  /health
  POST /v1/runs                       start a run (Idempotency-Key honoured)
  GET  /v1/runs/{run_id}              run object (completed/interrupted booleans)
  GET  /v1/runs/{run_id}/events       SSE from ?after_seq=N, closes on run.completed
  POST /v1/runs/{run_id}/steer        guidance delivered at the next turn boundary
  POST /v1/runs/{run_id}/stop         cancel the in-flight turn
  GET  /api/sessions                  session metas for the console
  GET  /api/sessions/{sid}/messages   session messages (Hermes message shape)

Every route but /health requires `Authorization: Bearer $OMP_API_SERVER_KEY`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from acp import AcpClient, AcpError
from omp_sessions import OmpSessionStore

TERMINAL_EVENT = "run.completed"
PORT = int(os.environ.get("OMP_PORT", "8642"))
API_KEY = os.environ.get("OMP_API_SERVER_KEY", "")
SESSIONS_ROOT = Path(os.environ.get("OMP_SESSIONS_ROOT", "/root/.omp/agent/sessions"))
AGENT_CWD = os.environ.get("OMP_AGENT_DIR", "/opt/agent")
MAX_EVENTS_PER_RUN = 20000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _auth_ok(authorization: str | None) -> bool:
    supplied = ""
    if authorization:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() == "bearer":
            supplied = token.strip()
    return bool(API_KEY and supplied and hmac.compare_digest(supplied, API_KEY))


class Run:
    """One engagement run: an omp ACP session driven by queued prompts."""

    def __init__(self, run_id: str, session_id: str, text: str) -> None:
        self.run_id = run_id
        self.session_id = session_id
        self.status = "started"
        self.completed = False
        self.interrupted = False
        self.output = ""
        self.error: str | None = None
        self.usage: dict[str, Any] | None = None
        self.created_at = _now()
        self.updated_at = self.created_at
        self.events: list[dict[str, Any]] = []
        self._seq = 0
        self._steer: list[str] = []
        self._task: asyncio.Task | None = None
        self._cond = asyncio.Condition()
        self._text = text

    # --- events ---------------------------------------------------------
    async def emit(self, event: str, **fields: Any) -> None:
        if len(self.events) >= MAX_EVENTS_PER_RUN:
            return
        self._seq += 1
        payload = {
            "seq": self._seq,
            "event": event,
            "run_id": self.run_id,
            "timestamp": _now(),
            **fields,
        }
        self.events.append(payload)
        self.updated_at = payload["timestamp"]
        async with self._cond:
            self._cond.notify_all()

    async def snapshot(self) -> dict[str, Any]:
        doc = {
            "run_id": self.run_id,
            "id": self.run_id,
            "session_id": self.session_id,
            "status": self.status,
            "completed": self.completed,
            "interrupted": self.interrupted,
            "partial": False,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "output": self.output,
        }
        if self.usage is not None:
            doc["usage"] = self.usage
        if self.error is not None:
            doc["error"] = self.error
        return doc

    def queue_steer(self, text: str) -> bool:
        if self.completed or self.status not in ("started", "running"):
            return False
        self._steer.append(text)
        return True

    async def wait_events(self, after_seq: int) -> AsyncIterator[dict[str, Any]]:
        """Yield events with seq > after_seq, waiting for new ones, until terminal."""
        index = 0
        delivered_seq = after_seq
        while True:
            while index < len(self.events):
                event = self.events[index]
                index += 1
                if event["seq"] > delivered_seq:
                    delivered_seq = event["seq"]
                    yield event
                    if event["event"] == TERMINAL_EVENT:
                        return
            if self.completed:
                # terminal without a terminal event (crash path): synthesize it
                if delivered_seq < self._seq or not self.events:
                    yield {
                        "seq": self._seq + 1,
                        "event": TERMINAL_EVENT,
                        "run_id": self.run_id,
                        "timestamp": _now(),
                    }
                return
            async with self._cond:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._cond.wait(), timeout=15.0)


class Registry:
    def __init__(self, acp: AcpClient, store: OmpSessionStore) -> None:
        self.acp = acp
        self.store = store
        self.runs: dict[str, Run] = {}
        self.by_key: dict[str, str] = {}

    # --- lifecycle ------------------------------------------------------
    async def create(self, text: str, *, session_id: str | None = None,
                     instructions: str | None = None,
                     idempotency_key: str | None = None) -> tuple[Run, bool]:
        if idempotency_key and idempotency_key in self.by_key:
            return self.runs[self.by_key[idempotency_key]], True

        sid = session_id or await self.acp.new_session(cwd=AGENT_CWD, mcp_servers=_mcp_servers())
        run_id = "run_" + uuid.uuid4().hex
        prompt = f"{instructions.strip()}\n\n{text}" if instructions else text
        run = Run(run_id, sid, prompt)
        self.runs[run_id] = run
        if idempotency_key:
            self.by_key[idempotency_key] = run_id
        run._task = asyncio.create_task(self._drive(run))
        return run, False

    async def _drive(self, run: Run) -> None:
        run.status = "running"
        await run.emit("run.started", session_id=run.session_id)
        try:
            while True:
                result = await self.acp.prompt(
                    run.session_id, run._text, on_update=_updates(run)
                )
                stop = (result or {}).get("stopReason")
                run.usage = (result or {}).get("usage") or run.usage
                if stop == "cancelled":
                    run.interrupted = True
                    run.status = "cancelled"
                    break
                if not run._steer:
                    run.status = "completed"
                    break
                run._text = run._steer.pop(0)
                await run.emit("run.steer", input=run._text)
        except AcpError as exc:
            run.status = "failed"
            run.error = str(exc)
            await run.emit("run.failed", error=str(exc))
        except Exception as exc:  # noqa: BLE001 - a crashed run must become terminal, not hang
            run.status = "failed"
            run.error = f"{type(exc).__name__}: {exc}"
            await run.emit("run.failed", error=run.error)
        finally:
            run.completed = True
            run.interrupted = run.interrupted or run.status == "cancelled"
            await run.emit(TERMINAL_EVENT, status=run.status)

    async def stop(self, run: Run) -> dict[str, Any]:
        if not run.completed:
            with contextlib.suppress(Exception):
                await self.acp.cancel(run.session_id)
            with contextlib.suppress(asyncio.TimeoutError, Exception):
                if run._task is not None:
                    await asyncio.wait_for(run._task, timeout=20)
            if not run.completed:
                run.interrupted = True
                run.completed = True
                run.status = "cancelled"
                await run.emit(TERMINAL_EVENT, status=run.status)
        return await run.snapshot()


def _mcp_servers() -> list[dict[str, Any]]:
    """MCP servers for THIS ACP session.

    Verified on omp 19.4.0: an ACP session sees only the servers announced in
    `session/new`; the profile's `mcp.json` is not consulted for ACP sessions (it exists for
    the interactive TUI). Each entry therefore carries its transport explicitly, or the
    agent rejects the session with "Unsupported MCP server transport: undefined".
    """
    out: list[dict[str, Any]] = []
    for name, env in (
        ("kali", "OMP_MCP_KALI_URL"),
        ("playwright", "OMP_MCP_PLAYWRIGHT_URL"),
    ):
        url = os.environ.get(env, "")
        if url:
            out.append({"type": "http", "name": name, "url": url, "headers": []})
    return out


def _updates(run: Run):
    async def on_update(update: dict[str, Any]) -> None:
        kind = str(update.get("sessionUpdate") or "")
        if kind in ("agent_message_chunk", "agent_message"):
            text = _part_text(update.get("content"))
            if text:
                run.output += text
                await run.emit("agent.message", text=text)
        elif kind == "agent_thought_chunk":
            await run.emit("agent.thought", text=_part_text(update.get("content")))
        elif kind.startswith("tool_call"):
            status = str(update.get("status") or "")
            fields = {
                "tool": update.get("name") or update.get("toolName") or "",
                "call_id": update.get("toolCallId") or "",
                "title": update.get("title") or "",
                "kind": update.get("kind") or "",
                "status": status,
            }
            if status in ("completed", "failed", "error"):
                fields["output"] = _content_text(update.get("content"))
                await run.emit("tool.result", **fields)
            else:
                fields["args"] = update.get("rawInput")
                await run.emit("tool.call", **fields)
        elif kind in ("usage_update", "session_info_update"):
            await run.emit(kind, **{k: v for k, v in update.items() if k != "sessionUpdate"})

    return on_update


def _part_text(content: Any) -> str:
    if isinstance(content, dict):
        text = content.get("text")
        return text if isinstance(text, str) else ""
    if isinstance(content, list):
        return "".join(
            part.get("text", "") for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    return ""


def _content_text(content: Any) -> str:
    if isinstance(content, list):
        out = []
        for part in content:
            if not isinstance(part, dict):
                continue
            inner = part.get("content")
            if isinstance(inner, dict) and isinstance(inner.get("text"), str):
                out.append(inner["text"])
            elif isinstance(part.get("text"), str):
                out.append(part["text"])
        return "\n".join(out)
    if isinstance(content, str):
        return content
    return _part_text(content)


app = FastAPI(title="omp-agent", version="1.0.0")
_state: dict[str, Any] = {}


def require_bearer(authorization: str | None = Header(default=None)) -> None:
    if not _auth_ok(authorization):
        raise HTTPException(status_code=401, detail="unauthorized")


@app.on_event("startup")
async def _startup() -> None:
    if not API_KEY:
        raise RuntimeError("OMP_API_SERVER_KEY is not set")
    acp = AcpClient(
        ["omp", "acp"],
        cwd=AGENT_CWD,
        env={**os.environ, "HOME": os.environ.get("HOME", "/root")},
    )
    info = await acp.start()
    _state["acp"] = acp
    _state["registry"] = Registry(acp, OmpSessionStore(SESSIONS_ROOT))
    _state["version"] = str((info.get("agentInfo") or {}).get("version") or "")


@app.on_event("shutdown")
async def _shutdown() -> None:
    acp = _state.get("acp")
    if acp is not None:
        await acp.close()


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"status": "ok", "platform": "omp", "version": _state.get("version", ""), "time": _now()}


@app.post("/v1/runs", dependencies=[Depends(require_bearer)])
async def create_run(request: Request) -> JSONResponse:
    body = await _json_body(request)
    text = body.get("input")
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(status_code=422, detail="input is required")
    for field in ("session_id", "instructions", "previous_response_id"):
        if body.get(field) is not None and not isinstance(body.get(field), str):
            raise HTTPException(status_code=422, detail=f"{field} must be a string")
    try:
        run, replayed = await _state["registry"].create(
            text,
            session_id=body.get("session_id") or None,
            instructions=body.get("instructions") or None,
            idempotency_key=request.headers.get("idempotency-key") or None,
        )
    except AcpError as exc:
        # The agent could not open a session (e.g. an MCP server is unreachable): the
        # caller gets a structured upstream error, never a bare 500.
        return JSONResponse(
            {"error": {"code": "agent_unavailable", "message": str(exc)}},
            status_code=502,
        )
    except Exception as exc:  # noqa: BLE001 - same contract for unexpected failures
        return JSONResponse(
            {"error": {"code": "agent_error", "message": f"{type(exc).__name__}: {exc}"}},
            status_code=502,
        )
    doc = await run.snapshot()
    doc["replayed"] = replayed
    return JSONResponse(doc, status_code=200 if replayed else 202)


@app.get("/v1/runs/{run_id}", dependencies=[Depends(require_bearer)])
async def get_run(run_id: str) -> dict[str, Any]:
    run = _state["registry"].runs.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run_not_found")
    return await run.snapshot()


@app.get("/v1/runs/{run_id}/events", dependencies=[Depends(require_bearer)])
async def run_events(run_id: str, after_seq: int = Query(default=0, ge=0)) -> StreamingResponse:
    run = _state["registry"].runs.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run_not_found")

    async def stream() -> AsyncIterator[bytes]:
        yield b": open\n\n"
        async for event in run.wait_events(after_seq):
            yield b"data: " + json.dumps(event).encode() + b"\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")


@app.post("/v1/runs/{run_id}/steer", dependencies=[Depends(require_bearer)])
async def steer_run(run_id: str, request: Request) -> dict[str, Any]:
    body = await _json_body(request)
    text = body.get("input")
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(status_code=422, detail="input is required")
    run = _state["registry"].runs.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run_not_found")
    if not run.queue_steer(text):
        return JSONResponse(
            {"error": {"code": "run_not_accepting_steer",
                       "message": "the run is not accepting guidance"}},
            status_code=409,
        )
    doc = await run.snapshot()
    doc["steer_queued"] = True
    return doc


@app.post("/v1/runs/{run_id}/stop", dependencies=[Depends(require_bearer)])
async def stop_run(run_id: str) -> dict[str, Any]:
    run = _state["registry"].runs.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run_not_found")
    return await _state["registry"].stop(run)


@app.get("/api/sessions", dependencies=[Depends(require_bearer)])
async def list_sessions(
    limit: int = Query(default=50, ge=1, le=500),
    include_children: bool = Query(default=True),
    scope: str = Query(default="all", pattern="^(all|engagement)$"),
) -> dict[str, Any]:
    registry = _state["registry"]
    rows = registry.store.list_sessions(limit=limit, include_children=include_children)
    run_sessions = {run.session_id for run in registry.runs.values()}
    for row in rows:
        row["origin"] = "run" if row["id"] in run_sessions else "tui"
    if scope == "engagement":
        rows = [row for row in rows if row["origin"] == "run"]
    return {"data": rows}


@app.get("/api/sessions/{session_id}/messages", dependencies=[Depends(require_bearer)])
async def session_messages(
    session_id: str,
    order: str = Query(default="oldest", pattern="^(oldest|latest)$"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=1000),
) -> dict[str, Any]:
    rows = _state["registry"].store.messages(
        session_id, order=order, offset=offset, limit=limit
    )
    return {"data": rows}


async def _json_body(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=422, detail="invalid JSON body") from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="JSON object expected")
    return body


def main() -> None:
    import uvicorn

    if not API_KEY:
        print("omp-agent: OMP_API_SERVER_KEY is not set; refusing to start", flush=True)
        raise SystemExit(2)
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="info")


if __name__ == "__main__":
    main()
