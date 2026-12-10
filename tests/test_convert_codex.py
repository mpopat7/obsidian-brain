import json
import os
import tempfile
import unittest
import contextlib
import io
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from scripts import analyze_inbox
from scripts import convert_codex as capture


UTC = timezone.utc


class CodexCaptureTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.vault = self.root / "vault"
        self.codex = self.root / "codex"
        self.inbox = self.vault / "00-inbox"
        self.sessions = self.codex / "sessions"
        self.archive = self.codex / "archived_sessions"
        self.inbox.mkdir(parents=True)
        self.sessions.mkdir(parents=True)
        self.archive.mkdir()

        self.originals = (
            capture.VAULT,
            capture.INBOX,
            capture.CODEX_DATA,
            capture.SESSION_DIRS,
            capture.SESSION_INDEX,
            capture.WATERMARK_PATH,
        )
        capture.VAULT = self.vault
        capture.INBOX = self.inbox
        capture.CODEX_DATA = self.codex
        capture.SESSION_DIRS = (self.sessions, self.archive)
        capture.SESSION_INDEX = self.codex / "session_index.jsonl"
        capture.WATERMARK_PATH = (
            self.vault / "99-archive" / "system" / "capture-state" / "codex.md"
        )

    def tearDown(self):
        (
            capture.VAULT,
            capture.INBOX,
            capture.CODEX_DATA,
            capture.SESSION_DIRS,
            capture.SESSION_INDEX,
            capture.WATERMARK_PATH,
        ) = self.originals
        self.tempdir.cleanup()

    def _write_session(self, session_id, timestamps, archived=False):
        records = [
            {
                "timestamp": timestamps[0],
                "type": "session_meta",
                "payload": {
                    "type": "session_meta",
                    "session_id": session_id,
                    "cwd": "/tmp/codex-project",
                },
            },
            {
                "timestamp": timestamps[0],
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "developer",
                    "content": [{"type": "input_text", "text": "private instructions"}],
                },
            },
            {
                "timestamp": timestamps[0],
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "First question"}],
                },
            },
            {
                "timestamp": timestamps[0],
                "type": "event_msg",
                "payload": {"type": "user_message", "message": "First question"},
            },
            {
                "timestamp": timestamps[0],
                "type": "event_msg",
                "payload": {"type": "agent_message", "message": "Working on it", "phase": "commentary"},
            },
            {
                "timestamp": timestamps[0],
                "type": "response_item",
                "payload": {"type": "custom_tool_call_output", "output": "secret tool output"},
            },
            {
                "timestamp": timestamps[0],
                "type": "event_msg",
                "payload": {"type": "agent_message", "message": "First answer", "phase": "final_answer"},
            },
            {
                "timestamp": timestamps[1],
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Second question"}],
                },
            },
            {
                "timestamp": timestamps[1],
                "type": "event_msg",
                "payload": {"type": "user_message", "message": "Second question"},
            },
            {
                "timestamp": timestamps[1],
                "type": "event_msg",
                "payload": {
                    "type": "thread_settings_applied",
                    "thread_settings": {"model": "gpt-test"},
                },
            },
            {
                "timestamp": timestamps[1],
                "type": "event_msg",
                "payload": {"type": "agent_message", "message": "Second answer", "phase": "final_answer"},
            },
        ]
        folder = self.archive if archived else self.sessions
        path = folder / f"rollout-{session_id}.jsonl"
        path.write_text("\n".join(json.dumps(record) for record in records) + "\n")
        old = datetime(2026, 8, 10, 10, 0, tzinfo=UTC).timestamp()
        os.utime(path, (old, old))
        return path

    def test_first_run_initializes_without_backfill(self):
        self._write_session("old", ("2026-08-09T08:00:00Z", "2026-08-09T09:00:00Z"))
        now = datetime(2026, 8, 10, 15, 0, tzinfo=UTC)

        result = capture.sweep(now=now)

        self.assertTrue(result["initialized"])
        self.assertEqual([], result["captured"])
        self.assertEqual(now, capture.read_watermark())

    def test_existing_inbox_watermark_moves_to_system_state(self):
        legacy = self.inbox / capture.LEGACY_WATERMARK_NAME
        legacy.write_text(
            "---\nwatermark: 2026-08-10T12:00:00Z\n---\nLegacy capture state.\n"
        )

        capture.sweep(now=datetime(2026, 8, 10, 15, 0, tzinfo=UTC))

        self.assertFalse(legacy.exists())
        self.assertTrue(capture.WATERMARK_PATH.exists())
        self.assertEqual(
            datetime(2026, 8, 10, 12, 0, tzinfo=UTC), capture.read_watermark()
        )

    def test_capture_uses_visible_messages_and_deduplicates(self):
        capture.initialize_watermark(datetime(2026, 8, 10, 12, 0, tzinfo=UTC))
        self._write_session("codex-new", ("2026-08-10T13:00:00Z", "2026-08-10T14:00:00Z"), archived=True)
        capture.SESSION_INDEX.write_text(
            json.dumps({"id": "codex-new", "thread_name": "Codex capture test", "updated_at": ""}) + "\n"
        )
        now = datetime(2026, 8, 10, 20, 0, tzinfo=UTC)

        first = capture.sweep(now=now)
        second = capture.sweep(now=now)

        self.assertEqual(1, len(first["captured"]))
        self.assertEqual([], second["captured"])
        note = first["captured"][0].read_text()
        self.assertIn("source: codex", note)
        self.assertIn('model: "gpt-test"', note)
        self.assertIn('title: "Codex capture test"', note)
        self.assertIn('session_id: "codex-new"', note)
        self.assertIn("## You", note)
        self.assertIn("## Codex", note)
        self.assertIn("Working on it", note)
        self.assertIn("Second answer", note)
        self.assertEqual(1, note.count("First question"))
        self.assertEqual(1, note.count("Second question"))
        self.assertNotIn("private instructions", note)
        self.assertNotIn("secret tool output", note)

    def test_analyzer_routes_codex(self):
        self.assertEqual("codex", analyze_inbox.SOURCE_DEST["codex"])

    def _response_record(self, role, text, timestamp):
        return {"timestamp": timestamp, "type": "response_item", "payload": {
            "type": "message", "role": role, "content": [
                {"type": "input_text" if role == "user" else "output_text", "text": text}
            ]}}

    def test_conflicting_user_formats_are_reported_without_capture(self):
        capture.initialize_watermark(datetime(2026, 8, 10, 12, 0, tzinfo=UTC))
        path = self._write_session("mixed", ("2026-08-10T13:00:00Z", "2026-08-10T14:00:00Z"))
        with path.open("a") as handle:
            handle.write(json.dumps(self._response_record(
                "user", "Unique response question", "2026-08-10T14:01:00Z")) + "\n")
        os.utime(path, (1, 1))
        now = datetime(2026, 8, 10, 20, 0, tzinfo=UTC)
        for dry_run in [True, False]:
            with self.subTest(dry_run=dry_run):
                result = capture.sweep(now=now, dry_run=dry_run)
                self.assertEqual([], result["captured"])
                self.assertEqual([], result["eligible"])
                self.assertEqual(path, result["errors"][0]["path"])
                self.assertIn("user", result["errors"][0]["reason"])
        self.assertEqual([], list(self.inbox.glob("*.md")))
        retry = capture.sweep(now=now)
        self.assertEqual(1, len(retry["errors"]))

    def test_conflicting_assistant_formats_do_not_hide_final_answer(self):
        records = [
            {"type": "event_msg", "payload": {"type": "agent_message", "message": "Progress"}},
            self._response_record("assistant", "Unique final answer", "2026-08-10T14:00:00Z"),
        ]
        with self.assertRaises(capture.ConflictingMessageFormats):
            capture.render_messages(records)

    def test_one_conflicting_session_does_not_block_another_capture(self):
        capture.initialize_watermark(datetime(2026, 8, 10, 12, 0, tzinfo=UTC))
        bad = self._write_session("bad", ("2026-08-10T13:00:00Z", "2026-08-10T14:00:00Z"))
        self._write_session("good", ("2026-08-10T13:00:00Z", "2026-08-10T14:00:00Z"))
        with bad.open("a") as handle:
            handle.write(json.dumps(self._response_record(
                "assistant", "Unmatched final answer", "2026-08-10T14:01:00Z")) + "\n")
        os.utime(bad, (1, 1))
        result = capture.sweep(now=datetime(2026, 8, 10, 20, 0, tzinfo=UTC))
        self.assertEqual(1, len(result["errors"]))
        self.assertEqual(1, len(result["captured"]))
        self.assertIn('session_id: "good"', result["captured"][0].read_text())

    def test_complete_mirrors_ignore_timestamp_skew_without_inflating_turns(self):
        records = []
        for n in [1, 2]:
            records.extend([
                {"timestamp": f"2026-08-10T13:0{n}:00Z", "type": "event_msg",
                 "payload": {"type": "user_message", "message": "Again"}},
                self._response_record("user", "Again", f"2026-08-10T13:0{n}:00.001Z"),
            ])
        self.assertEqual(1, capture._user_turns(records[:2]))
        self.assertEqual(2, capture._user_turns(records))
        self.assertEqual(2, capture.render_messages(records).count("Again"))

    def test_differing_assistant_phases_are_not_treated_as_mirrors(self):
        event = {"type": "event_msg", "payload": {
            "type": "agent_message", "message": "Done", "phase": "commentary"}}
        response = self._response_record("assistant", "Done", "2026-08-10T14:00:00Z")
        response["payload"]["phase"] = "final_answer"
        with self.assertRaises(capture.ConflictingMessageFormats):
            capture.render_messages([event, response])

    def test_conflicting_continuation_does_not_advance_saved_cursor(self):
        capture.initialize_watermark(datetime(2026, 8, 10, 12, 0, tzinfo=UTC))
        path = self._write_session("mixed-resumed", ("2026-08-10T13:00:00Z", "2026-08-10T14:00:00Z"))
        first = capture.sweep(now=datetime(2026, 8, 10, 20, 0, tzinfo=UTC))
        original = first["captured"][0].read_bytes()
        records = [
            {"timestamp": "2026-08-11T08:00:00Z", "type": "event_msg",
             "payload": {"type": "user_message", "message": "New event question"}},
            self._response_record("user", "Different response question", "2026-08-11T08:01:00Z"),
        ]
        with path.open("a") as handle:
            handle.write("\n".join(json.dumps(record) for record in records) + "\n")
        os.utime(path, (1, 1))
        now = datetime(2026, 8, 11, 14, 0, tzinfo=UTC)
        for _ in range(2):
            result = capture.sweep(now=now)
            self.assertEqual([], result["captured"])
            self.assertEqual(1, len(result["errors"]))
        self.assertEqual(original, first["captured"][0].read_bytes())
        self.assertEqual(1, len(list(self.inbox.glob("*.md"))))

    def test_standalone_cli_reports_conflict_and_exits_nonzero(self):
        result = {"initialized": False, "would_initialize": False, "captured": [],
                  "eligible": [], "errors": [{"path": Path("synthetic.jsonl"), "reason": "streams differ"}]}
        output = io.StringIO()
        with patch.object(capture, "sweep", return_value=result), patch("sys.argv", ["convert_codex.py"]), contextlib.redirect_stdout(output):
            with self.assertRaises(SystemExit) as exc:
                capture.main()
        self.assertEqual(1, exc.exception.code)
        self.assertIn("SKIPPED synthetic.jsonl: streams differ", output.getvalue())

    def test_resumed_chat_creates_delta_continuation(self):
        capture.initialize_watermark(datetime(2026, 8, 10, 12, 0, tzinfo=UTC))
        transcript = self._write_session(
            "codex-resumed",
            ("2026-08-10T13:00:00Z", "2026-08-10T14:00:00Z"),
        )
        first = capture.sweep(now=datetime(2026, 8, 10, 20, 0, tzinfo=UTC))
        filed = self.vault / "01-conversations" / "codex" / "filed-codex.md"
        filed.parent.mkdir(parents=True)
        first["captured"][0].rename(filed)

        resumed = [
            {
                "timestamp": "2026-08-11T08:00:00Z",
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": "Resumed Codex question"}
                    ],
                },
            },
            {
                "timestamp": "2026-08-11T08:01:00Z",
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": [
                        {"type": "output_text", "text": "Resumed Codex answer"}
                    ],
                },
            },
        ]
        with transcript.open("a") as handle:
            handle.write("\n".join(json.dumps(record) for record in resumed) + "\n")
        old = datetime(2026, 8, 11, 9, 0, tzinfo=UTC).timestamp()
        os.utime(transcript, (old, old))

        second = capture.sweep(now=datetime(2026, 8, 11, 14, 0, tzinfo=UTC))

        self.assertEqual(1, len(second["captured"]))
        note = second["captured"][0].read_text()
        body = note.split("\n---\n", 1)[1]
        self.assertIn("capture_revision: 2", note)
        self.assertIn('continuation_of: "filed-codex"', note)
        self.assertIn("[[filed-codex]]", body)
        self.assertIn("Resumed Codex question", body)
        self.assertIn("Resumed Codex answer", body)
        self.assertNotIn("First question", body)
        self.assertNotIn("First answer", body)

    def test_response_item_only_schema_ignores_injected_context(self):
        records = [
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": "# AGENTS.md instructions\n\nPrivate rules",
                        },
                        {
                            "type": "input_text",
                            "text": "<environment_context>private context</environment_context>",
                        },
                        {
                            "type": "input_text",
                            "text": "<recommended_plugins>\nHere is a list of plugins that are available but not installed.\n</recommended_plugins>",
                        },
                    ],
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Question one"}],
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Answer one"}],
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Question two"}],
                },
            },
        ]

        rendered = capture.render_messages(records)

        self.assertEqual(2, capture._user_turns(records))
        self.assertEqual("Question one", capture._session_title(records, Path("session.jsonl"), {}))
        self.assertIn("Question one", rendered)
        self.assertIn("Answer one", rendered)
        self.assertIn("Question two", rendered)
        self.assertNotIn("AGENTS.md", rendered)
        self.assertNotIn("environment_context", rendered)
        self.assertNotIn("recommended_plugins", rendered)

    def test_injected_plugin_list_does_not_make_one_task_eligible(self):
        capture.initialize_watermark(datetime(2026, 8, 10, 12, 0, tzinfo=UTC))
        path = self.sessions / "rollout-delegated.jsonl"
        records = [
            {
                "timestamp": "2026-08-10T13:00:00Z",
                "type": "session_meta",
                "payload": {"session_id": "delegated", "source": "mcp"},
            },
            {
                "timestamp": "2026-08-10T13:00:00Z",
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{
                        "type": "input_text",
                        "text": "<recommended_plugins>\nHere is a list of plugins that are available but not installed.\n</recommended_plugins>",
                    }],
                },
            },
            {
                "timestamp": "2026-08-10T13:01:00Z",
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Fix the continuation link"}],
                },
            },
        ]
        path.write_text("\n".join(json.dumps(record) for record in records) + "\n")
        old = datetime(2026, 8, 10, 14, 0, tzinfo=UTC).timestamp()
        os.utime(path, (old, old))

        result = capture.sweep(now=datetime(2026, 8, 10, 20, 0, tzinfo=UTC))

        self.assertEqual(1, capture._user_turns(records))
        self.assertEqual([], result["eligible"])
        self.assertEqual([], result["captured"])

    def test_older_schema_uses_assistant_response_items(self):
        records = [
            {
                "type": "event_msg",
                "payload": {
                    "type": "user_message",
                    "message": "<recommended_plugins>\nHere is a list of plugins that are available but not installed.\n</recommended_plugins>",
                },
            },
            {
                "type": "event_msg",
                "payload": {"type": "user_message", "message": "Question one"},
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Legacy answer"}],
                },
            },
            {
                "type": "event_msg",
                "payload": {"type": "user_message", "message": "Question two"},
            },
        ]

        rendered = capture.render_messages(records)

        self.assertEqual(2, capture._user_turns(records))
        self.assertEqual("Question one", capture._session_title(records, Path("session.jsonl"), {}))
        self.assertIn("Question one", rendered)
        self.assertIn("Legacy answer", rendered)
        self.assertIn("Question two", rendered)
        self.assertNotIn("recommended_plugins", rendered)



    def test_uncertain_thread_identity_is_not_a_shared_capture_key(self):
        records = [{"type": "session_meta", "payload": {
            "id": "different-thread", "session_id": "shared-session"}}]
        with self.assertRaises(capture.UnsupportedThreadIdentity):
            capture._session_id(records, Path("child.jsonl"))

    def test_legacy_thread_id_without_session_id_still_works(self):
        records = [{"type": "session_meta", "payload": {"id": "legacy-thread"}}]
        self.assertEqual("legacy-thread", capture._session_id(records, Path("legacy.jsonl")))

    def test_child_cannot_advance_parent_cursor_past_a_real_user_turn(self):
        capture.initialize_watermark(datetime(2026, 8, 10, 12, tzinfo=UTC))
        parent = self._write_session(
            "shared-session", ("2026-08-10T13:00:00Z", "2026-08-10T14:00:00Z"))
        records = capture._load_records(parent)
        records[0]["payload"]["id"] = "shared-session"
        parent.write_text("\n".join(json.dumps(r) for r in records) + "\n")
        os.utime(parent, (1, 1))
        now = datetime(2026, 8, 10, 20, tzinfo=UTC)
        first = capture.sweep(now=now)
        self.assertEqual(1, len(first["captured"]))
        original_note = first["captured"][0].read_bytes()
        records.extend([
            self._response_record("user", "Main continuation question", "2026-08-10T15:00:00Z"),
            self._response_record("assistant", "Main continuation answer", "2026-08-10T15:06:00Z")])
        parent.write_text("\n".join(json.dumps(r) for r in records) + "\n")
        child = self.sessions / "rollout-000-child.jsonl"
        child_records = [
            {"timestamp": "2026-08-10T15:01:00Z", "type": "session_meta", "payload": {
                "id": "child-thread", "session_id": "shared-session",
                "parent_thread_id": "shared-session"}},
            self._response_record("user", "Internal child task", "2026-08-10T15:01:00Z"),
            self._response_record("assistant", "Child answer", "2026-08-10T15:05:00Z")]
        child.write_text("\n".join(json.dumps(r) for r in child_records) + "\n")
        for path in (parent, child):
            os.utime(path, (1, 1))
        result = capture.sweep(now=now)
        self.assertEqual([], result["errors"])
        self.assertEqual(1, result["excluded_internal_threads"])
        self.assertEqual(1, len(result["captured"]))
        note = result["captured"][0].read_text()
        self.assertIn("Main continuation question", note)
        self.assertIn("Main continuation answer", note)
        self.assertNotIn("Internal child task", note)
        self.assertEqual(original_note, first["captured"][0].read_bytes())
        again = capture.sweep(now=now)
        self.assertEqual([], again["captured"])
        self.assertEqual([], again["errors"])
        self.assertEqual(1, again["excluded_internal_threads"])

    def _set_session_meta(self, path, **fields):
        records = capture._load_records(path)
        records[0]["payload"].update(fields)
        path.write_text("\n".join(json.dumps(record) for record in records) + "\n")
        os.utime(path, (1, 1))

    def test_parent_marker_excludes_internal_thread_without_source_marker(self):
        capture.initialize_watermark(datetime(2026, 8, 10, 12, tzinfo=UTC))
        path = self._write_session(
            "internal", ("2026-08-10T13:00:00Z", "2026-08-10T14:00:00Z"))
        self._set_session_meta(path, parent_thread_id="parent")
        result = capture.sweep(now=datetime(2026, 8, 10, 20, tzinfo=UTC))
        self.assertEqual([], result["captured"])
        self.assertEqual([], result["errors"])
        self.assertEqual(1, result["excluded_internal_threads"])
        self.assertEqual({}, capture.capture_states(self.vault, "codex"))

    def test_subagent_source_excludes_internal_thread_without_parent_marker(self):
        capture.initialize_watermark(datetime(2026, 8, 10, 12, tzinfo=UTC))
        path = self._write_session(
            "internal", ("2026-08-10T13:00:00Z", "2026-08-10T14:00:00Z"))
        self._set_session_meta(path, source={"subagent": "review"})
        result = capture.sweep(now=datetime(2026, 8, 10, 20, tzinfo=UTC))
        self.assertEqual([], result["captured"])
        self.assertEqual([], result["errors"])
        self.assertEqual(1, result["excluded_internal_threads"])

    def test_normal_fork_is_not_classified_as_internal_thread(self):
        capture.initialize_watermark(datetime(2026, 8, 10, 12, tzinfo=UTC))
        path = self._write_session(
            "fork", ("2026-08-10T13:00:00Z", "2026-08-10T14:00:00Z"))
        self._set_session_meta(path, id="fork", forked_from_id="original-thread")
        result = capture.sweep(now=datetime(2026, 8, 10, 20, tzinfo=UTC))
        self.assertEqual(1, len(result["captured"]))
        self.assertEqual([], result["errors"])
        self.assertEqual(0, result["excluded_internal_threads"])

    def test_distinct_identity_without_internal_metadata_remains_held(self):
        capture.initialize_watermark(datetime(2026, 8, 10, 12, tzinfo=UTC))
        path = self._write_session(
            "uncertain", ("2026-08-10T13:00:00Z", "2026-08-10T14:00:00Z"))
        self._set_session_meta(path, id="different-thread", source="vscode")
        result = capture.sweep(now=datetime(2026, 8, 10, 20, tzinfo=UTC))
        self.assertEqual([], result["captured"])
        self.assertEqual(1, len(result["errors"]))
        self.assertEqual(0, result["excluded_internal_threads"])

    def test_standalone_cli_reports_internal_exclusions_without_failing(self):
        result = {"initialized": False, "would_initialize": False, "captured": [],
                  "eligible": [], "errors": [], "excluded_internal_threads": 2}
        output = io.StringIO()
        with patch.object(capture, "sweep", return_value=result), patch("sys.argv", ["convert_codex.py"]), contextlib.redirect_stdout(output):
            capture.main()
        self.assertIn("2 internal child thread(s) excluded", output.getvalue())

    def test_assistant_only_tail_remains_held_without_changing_policy(self):
        capture.initialize_watermark(datetime(2026, 8, 10, 12, tzinfo=UTC))
        parent = self._write_session(
            "assistant-tail", ("2026-08-10T13:00:00Z", "2026-08-10T14:00:00Z"))
        now = datetime(2026, 8, 10, 20, tzinfo=UTC)
        first = capture.sweep(now=now)
        original_note = first["captured"][0].read_bytes()
        with parent.open("a") as handle:
            handle.write(json.dumps(self._response_record(
                "assistant", "Late answer", "2026-08-10T15:00:00Z")) + "\n")
        os.utime(parent, (1, 1))
        result = capture.sweep(now=now)
        self.assertEqual([], result["captured"])
        self.assertEqual([], result["errors"])
        self.assertEqual(original_note, first["captured"][0].read_bytes())

if __name__ == "__main__":
    unittest.main()
