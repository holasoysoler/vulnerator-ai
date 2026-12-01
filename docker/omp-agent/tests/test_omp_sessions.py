"""Tests for the omp -> Hermes session adapter (PURE STDLIB)."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from omp_sessions import OmpSessionStore  # noqa: E402


def epoch(iso: str) -> float:
    text = iso[:-1] + "+00:00" if iso.endswith("Z") else iso
    return datetime.fromisoformat(text).timestamp()


def write_lines(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def record(record_type: str, **fields: object) -> str:
    payload = {"type": record_type}
    payload.update(fields)
    return json.dumps(payload)


def message(record_id: str, parent_id: str | None, timestamp: str, **fields: object) -> str:
    inner = {"role": fields.pop("role"), "content": fields.pop("content")}
    inner.update(fields)
    return record("message", id=record_id, parentId=parent_id, timestamp=timestamp,
                  message=inner)


class OmpSessionStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "sessions"
        self.root.mkdir()

    def make_session(self, slug: str, filename: str, lines: list[str]) -> None:
        write_lines(self.root / slug / filename, lines)

    def store(self) -> OmpSessionStore:
        return OmpSessionStore(self.root)

    # -- fixtures ----------------------------------------------------------

    def main_session_lines(self) -> list[str]:
        return [
            record("title", title="Auto title", updatedAt="2026-12-01T10:00:00.000Z"),
            record("session", id="sess-1", timestamp="2026-12-01T09:59:58.000Z",
                   cwd="/work/project"),
            message("0a01", "root-1", "2026-12-01T10:00:01.000Z",
                    role="user", content=[{"type": "text", "text": "hello"}]),
            record("message", id="0a02", parentId="0a01",
                   timestamp="2026-12-01T10:00:02.000Z",
                   message={
                       "role": "assistant",
                       "content": [
                           {"type": "thinking", "thinking": "plan the answer"},
                           {"type": "thinking", "thinking": "then act"},
                           {"type": "text", "text": "working"},
                           {"type": "toolCall", "id": "call-1", "name": "read_file",
                            "arguments": {"path": "/work/project/x"}},
                       ],
                       "stopReason": "toolUse",
                   }),
            message("0a03", "0a02", "2026-12-01T10:00:03.000Z",
                    role="toolResult", content=[{"type": "text", "text": "file body"}],
                    toolCallId="call-1", toolName="read_file"),
            record("message", id="0a04", parentId="0a03",
                   timestamp="2026-12-01T10:00:04.000Z",
                   message={
                       "role": "assistant",
                       "content": [{"type": "text", "text": "done"}],
                       "stopReason": "stop",
                   }),
            record("title_change", title="Renamed session"),
            record("custom", customType="ignored", data={"x": 1}),
        ]

    def make_main_session(self) -> None:
        self.make_session("project", "2026-12-01T09-59-58-000Z_sess-1.jsonl",
                          self.main_session_lines())

    # -- metadata ----------------------------------------------------------

    def test_list_sessions_meta(self) -> None:
        self.make_main_session()
        sessions = self.store().list_sessions()
        self.assertEqual(len(sessions), 1)
        meta = sessions[0]
        self.assertEqual(meta["id"], "sess-1")
        self.assertEqual(meta["title"], "Renamed session")
        self.assertEqual(meta["cwd"], "/work/project")
        self.assertEqual(meta["created_at"], epoch("2026-12-01T09:59:58.000Z"))
        self.assertEqual(meta["last_active"], epoch("2026-12-01T10:00:04.000Z"))
        self.assertEqual(meta["ended_at"], epoch("2026-12-01T10:00:04.000Z"))
        self.assertEqual(meta["message_count"], 4)
        self.assertEqual(meta["tool_call_count"], 1)
        self.assertEqual(meta["parent_id"], "root-1")

    def test_ended_at_none_without_terminal_stop(self) -> None:
        self.make_session("project", "2026-12-01T09-00-00-000Z_sess-2.jsonl", [
            record("session", id="sess-2", timestamp="2026-12-01T09:00:00.000Z",
                   cwd="/work"),
            record("message", id="a1", parentId=None,
                   timestamp="2026-12-01T09:00:01.000Z",
                   message={"role": "assistant",
                            "content": [{"type": "text", "text": "partial"}],
                            "stopReason": "aborted"}),
        ])
        meta = self.store().find("sess-2")
        assert meta is not None
        self.assertIsNone(meta["ended_at"])

    def test_sessions_sorted_by_last_active(self) -> None:
        self.make_main_session()
        self.make_session("older", "2026-11-01T08-00-00-000Z_sess-old.jsonl", [
            record("session", id="sess-old", timestamp="2026-11-01T08:00:00.000Z",
                   cwd="/old"),
            message("m1", None, "2026-11-01T08:00:05.000Z",
                    role="user", content=[{"type": "text", "text": "old"}]),
        ])
        sessions = self.store().list_sessions()
        self.assertEqual([item["id"] for item in sessions], ["sess-1", "sess-old"])
        self.assertEqual(self.store().list_sessions(limit=1)[0]["id"], "sess-1")

    def test_find_unknown_and_traversal(self) -> None:
        self.make_main_session()
        store = self.store()
        self.assertIsNone(store.find("nope"))
        self.assertIsNone(store.find("../../etc/passwd"))
        self.assertEqual(store.messages("../../etc/passwd"), [])
        self.assertEqual(store.messages("nope"), [])

    def test_malformed_lines_ignored(self) -> None:
        lines = self.main_session_lines()
        lines.insert(1, "{not json")
        lines.insert(4, "")
        lines.insert(6, json.dumps([1, 2, 3]))
        lines.append('{"type": "message", "id": "broken"')
        self.make_session("project", "2026-12-01T09-59-58-000Z_sess-1.jsonl", lines)
        sessions = self.store().list_sessions()
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["message_count"], 4)
        self.assertEqual(sessions[0]["tool_call_count"], 1)

    def test_include_children_accepted(self) -> None:
        self.make_main_session()
        self.assertEqual(len(self.store().list_sessions(include_children=False)), 1)

    # -- message mapping ---------------------------------------------------

    def test_messages_mapping(self) -> None:
        self.make_main_session()
        rows = self.store().messages("sess-1")
        self.assertEqual([row["role"] for row in rows],
                         ["user", "assistant", "tool", "assistant"])

        user, assistant, tool, final = rows

        self.assertEqual(user["id"], int("0a01", 16))
        self.assertEqual(user["timestamp"], epoch("2026-12-01T10:00:01.000Z"))
        self.assertEqual(user["content"], "hello")

        self.assertEqual(assistant["id"], int("0a02", 16))
        self.assertEqual(assistant["content"], "working")
        self.assertEqual(assistant["reasoning"], "plan the answer\nthen act")
        self.assertEqual(assistant["tool_calls"], [{
            "id": "call-1",
            "type": "function",
            "function": {
                "name": "read_file",
                "arguments": json.dumps({"path": "/work/project/x"}),
            },
        }])

        self.assertEqual(tool["id"], int("0a03", 16))
        self.assertEqual(tool["role"], "tool")
        self.assertEqual(tool["tool_name"], "read_file")
        self.assertEqual(tool["tool_call_id"], "call-1")
        self.assertEqual(tool["content"], "file body")

        self.assertNotIn("tool_calls", final)
        self.assertIsNone(final["reasoning"])

    def test_tool_call_arguments_kept_as_json_string(self) -> None:
        self.make_session("project", "2026-12-01T09-59-58-000Z_sess-1.jsonl", [
            record("session", id="sess-1", timestamp="2026-12-01T10:00:00.000Z",
                   cwd="/work"),
            record("message", id="a1", parentId=None,
                   timestamp="2026-12-01T10:00:01.000Z",
                   message={"role": "assistant", "content": [
                       {"type": "toolCall", "id": "c1", "name": "shell",
                        "arguments": "{\"command\": \"ls\"}"},
                   ]}),
        ])
        rows = self.store().messages("sess-1")
        self.assertEqual(rows[0]["tool_calls"][0]["function"]["arguments"],
                         "{\"command\": \"ls\"}")

    def test_custom_and_unknown_role_skipped(self) -> None:
        self.make_session("project", "2026-12-01T09-59-58-000Z_sess-1.jsonl", [
            record("session", id="sess-1", timestamp="2026-12-01T10:00:00.000Z",
                   cwd="/work"),
            record("custom_message", content="not a message"),
            record("message", id="sys", parentId=None,
                   timestamp="2026-12-01T10:00:01.000Z",
                   message={"role": "system", "content": "rules"}),
            message("0a01", None, "2026-12-01T10:00:02.000Z",
                    role="user", content=[{"type": "text", "text": "hi"}]),
        ])
        rows = self.store().messages("sess-1")
        self.assertEqual([row["id"] for row in rows], [int("0a01", 16)])

    # -- paging ------------------------------------------------------------

    def paged_session(self) -> None:
        lines = [record("session", id="sess-page",
                        timestamp="2026-12-01T09:00:00.000Z", cwd="/work")]
        for index in range(1, 6):
            lines.append(message("0b%02d" % index, None,
                                 "2026-12-01T09:00:%02d.000Z" % index,
                                 role="user",
                                 content=[{"type": "text", "text": "m%d" % index}]))
        self.make_session("work", "2026-12-01T09-00-00-000Z_sess-page.jsonl", lines)

    def test_latest_paging_is_tail(self) -> None:
        self.paged_session()
        store = self.store()
        tail = store.messages("sess-page", order="latest", limit=2)
        self.assertEqual([row["id"] for row in tail], [int("0b04", 16), int("0b05", 16)])
        older = store.messages("sess-page", order="latest", offset=2, limit=2)
        self.assertEqual([row["id"] for row in older], [int("0b02", 16), int("0b03", 16)])
        beyond = store.messages("sess-page", order="latest", offset=10, limit=2)
        self.assertEqual(beyond, [])

    def test_oldest_paging_from_offset(self) -> None:
        self.paged_session()
        store = self.store()
        page = store.messages("sess-page", order="oldest", offset=1, limit=2)
        self.assertEqual([row["id"] for row in page], [int("0b02", 16), int("0b03", 16)])
        self.assertEqual(store.messages("sess-page", order="oldest", limit=0), [])
        self.assertEqual(store.messages("sess-page", order="oldest", offset=5), [])

    def test_appended_message_is_visible(self) -> None:
        self.paged_session()
        path = self.root / "work" / "2026-12-01T09-00-00-000Z_sess-page.jsonl"
        store = self.store()
        self.assertEqual([row["id"] for row in store.messages("sess-page")][-1],
                         int("0b05", 16))
        with path.open("a", encoding="utf-8") as handle:
            handle.write(message("0b06", None, "2026-12-01T09:00:06.000Z",
                                 role="user", content=[{"type": "text", "text": "m6"}]) + "\n")
        self.assertEqual([row["id"] for row in store.messages("sess-page")][-1],
                         int("0b06", 16))
        self.assertEqual(store.messages("sess-page", order="latest", limit=1)[0]["id"],
                         int("0b06", 16))

    def test_ids_are_positive_stable_and_unique(self) -> None:
        self.make_session("ids", "2026-12-01T09-00-00-000Z_sess-ids.jsonl", [
            record("session", id="sess-ids", timestamp="2026-12-01T09:00:00.000Z",
                   cwd="/work"),
            message("0a01", None, "2026-12-01T09:00:01.000Z",
                    role="user", content=[{"type": "text", "text": "first"}]),
            record("message", id="msg-alpha", parentId=None,
                   timestamp="2026-12-01T09:00:02.000Z",
                   message={"role": "user",
                            "content": [{"type": "text", "text": "second"}]}),
            record("message", parentId=None,
                   timestamp="2026-12-01T09:00:03.000Z",
                   message={"role": "user",
                            "content": [{"type": "text", "text": "third"}]}),
        ])
        store = self.store()
        first = [row["id"] for row in store.messages("sess-ids")]
        self.assertEqual(len(first), 3)
        for message_id in first:
            self.assertIs(type(message_id), int)
            self.assertGreater(message_id, 0)
        self.assertEqual(len(set(first)), 3)
        self.assertEqual(first[0], int("0a01", 16))
        self.assertEqual(
            first[1],
            int(hashlib.sha1(b"msg-alpha").hexdigest()[:15], 16),
        )
        # Same file, same store and a fresh store: identical ids (idempotent re-parse).
        self.assertEqual(first, [row["id"] for row in store.messages("sess-ids")])
        self.assertEqual(first, [row["id"] for row in self.store().messages("sess-ids")])

    def test_bad_order_rejected(self) -> None:
        self.paged_session()
        with self.assertRaises(ValueError):
            self.store().messages("sess-page", order="newest")


    def test_meta_carries_identity_usage_and_parent(self) -> None:
        lines = [
            record("session", id="sess-meta", timestamp="2026-12-01T09:00:00.000Z",
                   cwd="/opt/agent"),
            record("model_change", model="deepseek-v4-flash", resolvedModelIsFallback=False,
                   timestamp="2026-12-01T09:00:01.000Z"),
            record("model_usage", model="deepseek-v4-flash", provider="deepseek", purpose="chat",
                   usage={"input": 120, "output": 340,
                          "cost": {"input": 0.01, "output": 0.02, "total": 0.03}},
                   timestamp="2026-12-01T09:00:02.000Z"),
            record("message", id="m1", parentId="root", timestamp="2026-12-01T09:00:03.000Z",
                   message={"role": "user", "content": [{"type": "text", "text": "hi"}]}),
            record("message", id="m2", parentId="m1", timestamp="2026-12-01T09:00:04.000Z",
                   message={"role": "assistant", "content": [{"type": "text", "text": "ok"}],
                            "stopReason": "endTurn"}),
        ]
        self.make_session("meta", "2026-12-01T09-00-00_sess-meta.jsonl", lines)
        meta = self.store().find("sess-meta")
        assert meta is not None
        self.assertEqual(meta["source"], "omp")
        self.assertEqual(meta["model"], "deepseek/deepseek-v4-flash")
        self.assertEqual(meta["started_at"], epoch("2026-12-01T09:00:00.000Z"))
        self.assertEqual(meta["input_tokens"], 120)
        self.assertEqual(meta["output_tokens"], 340)
        self.assertAlmostEqual(meta["cost_usd"], 0.03)
        self.assertEqual(meta["parent_id"], "root")

    def test_subagent_parent_is_preserved(self) -> None:
        lines = [
            record("session", id="child-1", timestamp="2026-12-01T09:10:00.000Z", cwd="/opt/agent"),
            record("message", id="c1", parentId="parent-sess",
                   timestamp="2026-12-01T09:10:01.000Z",
                   message={"role": "assistant", "content": [{"type": "text", "text": "x"}]}),
        ]
        self.make_session("child", "2026-12-01T09-10-00_child-1.jsonl", lines)
        meta = self.store().find("child-1")
        assert meta is not None
        self.assertEqual(meta["parent_id"], "parent-sess")
        # Without usage records the accounting stays null rather than inventing numbers.
        self.assertIsNone(meta["input_tokens"])
        self.assertIsNone(meta["cost_usd"])


if __name__ == "__main__":
    unittest.main()
