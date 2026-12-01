"""vulnerator-mcp: deterministic domain tools proxied to vulnerator-api.

Transport: stdio by default (no network surface of its own); ``--http`` serves the
streamable-HTTP endpoint at /mcp behind VULNERATOR_MCP_INBOUND_TOKEN.
"""

from __future__ import annotations

import hmac
import json
import os
import sys
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

API_BASE_URL = os.environ.get("VULNERATOR_API_BASE_URL", "http://vulnerator-api:8642").rstrip("/")
API_SERVER_KEY = os.environ.get("VULNERATOR_API_SERVER_KEY", "")
TIMEOUT = float(os.environ.get("VULNERATOR_TIMEOUT", "30"))

mcp = FastMCP("vulnerator-mcp")


def _auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {API_SERVER_KEY}"}


async def _call(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
) -> Any:
    """One request to vulnerator-api; failures become an ``error`` payload, never a raise."""
    try:
        async with httpx.AsyncClient(base_url=API_BASE_URL, timeout=TIMEOUT) as client:
            response = await client.request(
                method, path, headers=_auth_headers(), params=params, json=json_body
            )
            response.raise_for_status()
            return response.json()
    except Exception as exc:  # transport, timeout, auth and validation failures alike
        return {"error": f"{type(exc).__name__}: {exc}"}


@mcp.tool()
async def finding_record(
    title: str,
    severity: str,
    description: str = "",
    technique_ids: list[str] | None = None,
    asset: str | None = None,
    evidence: list[dict] | None = None,
) -> dict:
    """Record one advisory finding (advisory only: nothing is scanned or contacted)."""
    payload = {
        "title": title,
        "severity": severity,
        "description": description,
        "technique_ids": technique_ids or [],
        "asset": asset,
        "evidence": evidence or [],
    }
    return await _call("POST", "/v1/findings", json_body=payload)


@mcp.tool()
async def finding_list(
    severity: str | None = None,
    status: str | None = None,
    technique_id: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict:
    """List recorded findings, newest first, with the matching total."""
    params: dict[str, Any] = {"limit": limit, "offset": offset}
    for name, value in (
        ("severity", severity),
        ("status", status),
        ("technique_id", technique_id),
    ):
        if value is not None:
            params[name] = value
    return await _call("GET", "/v1/findings", params=params)


@mcp.tool()
async def finding_get(finding_id: str) -> dict:
    """Fetch one recorded finding by id."""
    return await _call("GET", f"/v1/findings/{finding_id}")


@mcp.tool()
async def finding_update(
    finding_id: str,
    title: str | None = None,
    severity: str | None = None,
    status: str | None = None,
    description: str | None = None,
    technique_ids: list[str] | None = None,
    asset: str | None = None,
) -> dict:
    """Update the given fields of one finding; omitted fields are left untouched."""
    payload = {
        name: value
        for name, value in (
            ("title", title),
            ("severity", severity),
            ("status", status),
            ("description", description),
            ("technique_ids", technique_ids),
            ("asset", asset),
        )
        if value is not None
    }
    return await _call("PATCH", f"/v1/findings/{finding_id}", json_body=payload)


@mcp.tool()
async def advisory_lookup(
    query: str | None = None,
    technique_id: str | None = None,
    limit: int = 5,
) -> dict:
    """Look up advisory guidance in the checked-in purple-team corpus."""
    payload: dict[str, Any] = {"limit": limit}
    if query is not None:
        payload["query"] = query
    if technique_id is not None:
        payload["technique_id"] = technique_id
    return await _call("POST", "/v1/advisory/lookup", json_body=payload)


@mcp.tool()
async def report_export(format: str = "sarif") -> dict:
    """Export the recorded findings as SARIF 2.1.0 or a Markdown report."""
    if format not in ("sarif", "markdown"):
        return {"error": "ValueError: format must be 'sarif' or 'markdown'"}
    try:
        async with httpx.AsyncClient(base_url=API_BASE_URL, timeout=TIMEOUT) as client:
            response = await client.get(f"/v1/reports/{format}", headers=_auth_headers())
            response.raise_for_status()
            content = json.dumps(response.json()) if format == "sarif" else response.text
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}
    return {"format": format, "content": content}


class _BearerGuard:
    """ASGI wrapper: /healthz is open, every /mcp* request needs the inbound token."""

    def __init__(self, app: Any, token: str) -> None:
        self.app = app
        self.token = token

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path == "/healthz":
            await _send_json(send, 200, {"status": "ok"})
            return

        if path == "/mcp" or path.startswith("/mcp/"):
            supplied = ""
            for name, value in scope.get("headers") or []:
                if name.lower() == b"authorization":
                    scheme, _, token = value.decode("latin-1").partition(" ")
                    if scheme.lower() == "bearer":
                        supplied = token.strip()
                    break
            if not supplied or not hmac.compare_digest(supplied, self.token):
                await _send_json(send, 401, {"detail": "unauthorized"})
                return

        await self.app(scope, receive, send)


async def _send_json(send: Any, status: int, payload: dict[str, Any]) -> None:
    body = json.dumps(payload).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def _serve_http() -> None:
    token = os.environ.get("VULNERATOR_MCP_INBOUND_TOKEN", "")
    if not token:
        print(
            "vulnerator-mcp: VULNERATOR_MCP_INBOUND_TOKEN is not set; refusing --http",
            file=sys.stderr,
        )
        raise SystemExit(2)
    if not API_SERVER_KEY:
        print(
            "vulnerator-mcp: VULNERATOR_API_SERVER_KEY is not set; refusing --http",
            file=sys.stderr,
        )
        raise SystemExit(2)

    import uvicorn

    uvicorn.run(
        _BearerGuard(mcp.streamable_http_app(), token),
        host=os.environ.get("MCP_HTTP_HOST", "0.0.0.0"),
        port=int(os.environ.get("MCP_HTTP_PORT", "8770")),
        log_level="info",
    )


def main() -> None:
    if "--http" in sys.argv[1:]:
        _serve_http()
        return
    if not API_SERVER_KEY:
        print(
            "vulnerator-mcp: VULNERATOR_API_SERVER_KEY is not set; refusing stdio",
            file=sys.stderr,
        )
        raise SystemExit(2)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
