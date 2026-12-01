"""vulnerator-api: deterministic advisory findings service.

Records findings, looks guidance up in the checked-in corpus and exports reports.
Nothing here calls a model or contacts a target.
"""

from __future__ import annotations

import hmac
import os
import sys
from datetime import datetime, timezone
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Response,
)
from fastapi.responses import JSONResponse, PlainTextResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .advisory import lookup
from .db import connect, init_db
from .reports import render_markdown, render_sarif

Severity = Literal["critical", "high", "medium", "low", "info"]
Status = Literal["open", "triaged", "mitigated", "accepted", "closed"]
TechniqueId = Annotated[str, StringConstraints(pattern=r"^T\d{4}(\.\d{3})?$")]

COLUMNS = (
    "id, title, severity, status, technique_ids, asset, description, "
    "evidence, created_at, updated_at"
)


def _api_key() -> str:
    return os.environ.get("VULNERATOR_API_SERVER_KEY", "")


def require_bearer(authorization: Annotated[str | None, Header()] = None) -> None:
    """Reject anything that does not carry the configured bearer token."""
    supplied = ""
    if authorization:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() == "bearer":
            supplied = token.strip()
    expected = _api_key()
    if not expected or not supplied or not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="unauthorized")


class FindingCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    severity: Severity
    status: Status = "open"
    technique_ids: list[TechniqueId] = Field(default_factory=list)
    asset: str | None = None
    description: str = ""
    evidence: list[dict[str, Any]] = Field(default_factory=list)


class FindingPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=200)
    severity: Severity | None = None
    status: Status | None = None
    technique_ids: list[TechniqueId] | None = None
    asset: str | None = None
    description: str | None = None


class AdvisoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str | None = Field(default=None, min_length=1)
    technique_id: str | None = Field(default=None, min_length=1)
    limit: int = Field(default=5, ge=1, le=20)

    @model_validator(mode="after")
    def _exactly_one(self) -> "AdvisoryRequest":
        if (self.query is None) == (self.technique_id is None):
            raise ValueError("exactly one of query or technique_id is required")
        return self


def _shape(row: dict[str, Any]) -> dict[str, Any]:
    finding = dict(row)
    finding["id"] = str(finding["id"])
    for key in ("created_at", "updated_at"):
        value = finding.get(key)
        if isinstance(value, datetime):
            finding[key] = value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    finding["evidence"] = finding.get("evidence") or []
    return finding


def _uuid_or_404(value: str) -> str:
    try:
        return str(UUID(value))
    except ValueError:
        raise HTTPException(status_code=404, detail="not_found") from None


def _fetch(finding_id: str) -> dict[str, Any] | None:
    with connect() as conn, conn.cursor() as cur:
        cur.execute(f"select {COLUMNS} from findings where id = %s", (finding_id,))
        row = cur.fetchone()
    return _shape(row) if row else None


def _all_findings() -> list[dict[str, Any]]:
    with connect() as conn, conn.cursor() as cur:
        cur.execute(f"select {COLUMNS} from findings order by created_at desc, id")
        return [_shape(row) for row in cur.fetchall()]


app = FastAPI(title="vulnerator-api", version="0.1.0")
router = APIRouter(prefix="/v1", dependencies=[Depends(require_bearer)])


@router.post("/findings", status_code=201)
def create_finding(payload: FindingCreate) -> dict[str, Any]:
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"insert into findings (title, severity, status, technique_ids, asset, description, evidence) "
            f"values (%s, %s, %s, %s, %s, %s, %s) returning {COLUMNS}",
            (
                payload.title,
                payload.severity,
                payload.status,
                payload.technique_ids,
                payload.asset,
                payload.description,
                Jsonb(payload.evidence),
            ),
        )
        row = cur.fetchone()
    return _shape(row)


@router.get("/findings")
def list_findings(
    severity: Annotated[Severity | None, Query()] = None,
    status: Annotated[Status | None, Query()] = None,
    technique_id: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if severity is not None:
        clauses.append("severity = %s")
        params.append(severity)
    if status is not None:
        clauses.append("status = %s")
        params.append(status)
    if technique_id is not None:
        clauses.append("%s = ANY(technique_ids)")
        params.append(technique_id)
    where = f" where {' and '.join(clauses)}" if clauses else ""

    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"select {COLUMNS} from findings{where} order by created_at desc, id limit %s offset %s",
            (*params, limit, offset),
        )
        rows = cur.fetchall()
        cur.execute(f"select count(*) as total from findings{where}", tuple(params))
        total = cur.fetchone()["total"]

    return {"items": [_shape(row) for row in rows], "total": int(total)}


@router.get("/findings/{finding_id}")
def get_finding(finding_id: str) -> dict[str, Any]:
    finding = _fetch(_uuid_or_404(finding_id))
    if finding is None:
        raise HTTPException(status_code=404, detail="not_found")
    return finding


@router.patch("/findings/{finding_id}")
def update_finding(finding_id: str, payload: FindingPatch) -> dict[str, Any]:
    ident = _uuid_or_404(finding_id)
    data = payload.model_dump(exclude_unset=True)

    updates: list[str] = []
    params: list[Any] = []
    for field in ("title", "severity", "status", "technique_ids", "description"):
        if data.get(field) is not None:
            updates.append(f"{field} = %s")
            params.append(data[field])
    if "asset" in data:
        updates.append("asset = %s")
        params.append(data["asset"])

    if not updates:
        finding = _fetch(ident)
        if finding is None:
            raise HTTPException(status_code=404, detail="not_found")
        return finding

    updates.append("updated_at = now()")
    params.append(ident)
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"update findings set {', '.join(updates)} where id = %s returning {COLUMNS}",
            tuple(params),
        )
        row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    return _shape(row)


@router.delete("/findings/{finding_id}", status_code=204)
def delete_finding(finding_id: str) -> Response:
    ident = _uuid_or_404(finding_id)
    with connect() as conn, conn.cursor() as cur:
        cur.execute("delete from findings where id = %s", (ident,))
        deleted = cur.rowcount
    if not deleted:
        raise HTTPException(status_code=404, detail="not_found")
    return Response(status_code=204)


@router.post("/advisory/lookup")
def advisory_lookup(payload: AdvisoryRequest) -> dict[str, Any]:
    return {"results": lookup(payload.query, payload.technique_id, payload.limit)}


@router.get("/reports/sarif")
def sarif_report() -> Response:
    return JSONResponse(render_sarif(_all_findings()), media_type="application/json")


@router.get("/reports/markdown")
def markdown_report() -> Response:
    return PlainTextResponse(render_markdown(_all_findings()), media_type="text/markdown")


app.include_router(router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "vulnerator-api", "version": "0.1.0"}


def main() -> None:
    if not _api_key():
        print(
            "vulnerator-api: VULNERATOR_API_SERVER_KEY is not set; refusing to start",
            file=sys.stderr,
        )
        raise SystemExit(2)
    try:
        init_db()
    except Exception as exc:  # noqa: BLE001 - startup must fail loudly with the cause
        print(f"vulnerator-api: database initialisation failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    import uvicorn

    uvicorn.run(
        app,
        host=os.environ.get("VULNERATOR_API_HOST", "0.0.0.0"),
        port=int(os.environ.get("VULNERATOR_API_PORT", "8642")),
        log_level="info",
    )


if __name__ == "__main__":
    main()
