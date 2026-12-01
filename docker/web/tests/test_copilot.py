"""Tests for the Copilot contract (server-side aggregates over the store)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixtures import synthetic_session as fx  # noqa: E402
from trace_store import TraceStore  # noqa: E402
from web_app import build_copilot  # noqa: E402


def _store():
    st = TraceStore()
    st.upsert_session(fx.session_meta())
    return st


def test_copilot_reports_browser_findings_and_session():
    st = _store()
    st.ingest_messages(fx.SID, fx.messages())
    doc = build_copilot(st, fx.SID)
    assert doc["session"]["id"] == fx.SID
    assert doc["browser"]["url"] == "http://shop.example.com/item?id=1"
    assert doc["browser"]["title"] == "Shop item"
    assert doc["findings"] >= 1
    assert doc["max_seq"] == st.max_seq()
    assert doc["running"] == []


def test_copilot_lists_running_calls_without_results():
    st = _store()
    st.ingest_messages(fx.SID, [m for m in fx.messages() if m.get("tool_call_id") != "call_nmap"])
    doc = build_copilot(st, fx.SID)
    assert any(call["call_id"] == "call_nmap" for call in doc["running"])
    assert all(call["category"] == "shell" for call in doc["running"])


def test_copilot_without_sessions_is_empty_but_not_an_error():
    doc = build_copilot(TraceStore())
    assert doc["session"] is None and doc["running"] == [] and doc["browser"] is None
