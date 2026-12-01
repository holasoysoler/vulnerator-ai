"""Postgres access for vulnerator-api: one short-lived connection per request."""

from __future__ import annotations

import os
import time

import psycopg
from psycopg.rows import dict_row

DDL = """
create table if not exists findings (
  id uuid primary key default gen_random_uuid(),
  title text not null,
  severity text not null check (severity in ('critical','high','medium','low','info')),
  status text not null default 'open' check (status in ('open','triaged','mitigated','accepted','closed')),
  technique_ids text[] not null default '{}',
  asset text,
  description text not null default '',
  evidence jsonb not null default '[]'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index if not exists findings_created_idx on findings (created_at desc);
create index if not exists findings_severity_idx on findings (severity);
create index if not exists findings_status_idx on findings (status);
create index if not exists findings_techniques_idx on findings using gin (technique_ids);
"""


def connect() -> psycopg.Connection:
    """Open one connection for the caller's request; the caller closes it."""
    dsn = os.environ.get("DATABASE_URL", "")
    if not dsn:
        raise RuntimeError("DATABASE_URL is not set")
    return psycopg.connect(dsn, connect_timeout=5, row_factory=dict_row)


def init_db(timeout: float = 60.0, interval: float = 2.0) -> None:
    """Create the schema, retrying while Postgres finishes starting up."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            with connect() as conn, conn.cursor() as cur:
                cur.execute(DDL)
            return
        except psycopg.Error:
            if time.monotonic() + interval > deadline:
                raise
            time.sleep(interval)
