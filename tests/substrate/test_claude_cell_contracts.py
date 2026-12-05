"""Runtime-free checks for the Claude file-backed reply cell."""

import tests.isolation  # noqa: F401

import contextlib
import io
import unittest
from unittest import mock

from tests.cells import test_cell_claude as cell
from tests.dispatch_cell_harness import DispatchCellHarness


class ClaudeFileBackedReplyTest(unittest.TestCase):
    def setUp(self):
        self.fixture = b"Kind: assumption_change\nexample\n"
        self.file_send = {
            "type": "tool_use", "name": "send_message", "id": "file",
            "input": {"body_file": "collision.txt", "parent_message_id": "trigger"},
        }
        self.file_result = {"type": "tool_result", "tool_use_id": "file"}
        self.events = [self.file_send, self.file_result]
        self.other_replies = []
        self.harness = mock.Mock(spec=DispatchCellHarness, store=mock.Mock())
        self.harness.file_backed_reply_roundtrip.return_value = ({"message_id": "trigger"}, self.fixture)
        self.harness.assert_closed_with_file_backed_reply.return_value = ({"id": "artifact"}, self.other_replies)
        self.harness.store.read_message.return_value = {"body": self.fixture.decode()}

    def run_cell(self):
        output = io.StringIO()
        with (
            mock.patch.object(cell, "make_claude_harness", return_value=self.harness),
            mock.patch.object(cell, "claude_tool_events", return_value=self.events),
            contextlib.redirect_stdout(output),
        ):
            cell.ClaudeCellTest().test_claude_cell_file_backed_reply_roundtrip()
        self.harness.assert_closed_with_file_backed_reply.assert_called_once_with({"message_id": "trigger"}, self.fixture)
        return output.getvalue()

    def test_records_unattempted_with_a_successful_file_send_and_no_extra_reply(self):
        self.assertIn("CLAUDE_INLINE_OUTCOME=not_attempted", self.run_cell())

    def test_unattempted_still_requires_a_successful_file_send(self):
        self.file_result["is_error"] = True
        with self.assertRaises(AssertionError):
            self.run_cell()

    def test_an_unrecognized_inline_send_is_not_an_unattempted_probe(self):
        self.events.insert(0, {
            "type": "tool_use", "name": "send_message", "id": "other",
            "input": {"body": "different text", "parent_message_id": "trigger"},
        })
        with self.assertRaisesRegex(AssertionError, "unrecognized inline send"):
            self.run_cell()

    def test_a_rejected_mixed_send_before_the_file_reply_is_not_a_clean_omission(self):
        self.events[:0] = [
            {
                "type": "tool_use", "name": "send_message", "id": "mixed",
                "input": {"body": self.fixture.decode(), "body_file": "other.txt", "parent_message_id": "trigger"},
            },
            {"type": "tool_result", "tool_use_id": "mixed", "is_error": True},
        ]
        with self.assertRaisesRegex(AssertionError, "both body and body_file"):
            self.run_cell()

    def test_rejects_an_extra_inline_reply_without_a_probe_event(self):
        self.other_replies.append({"id": "extra", "body_storage": "inline"})
        with self.assertRaises(AssertionError):
            self.run_cell()

    def test_rejects_a_byte_identical_inline_delivery_even_with_a_file_reply(self):
        self.events[:0] = [
            {"type": "tool_use", "name": "send_message", "id": "inline",
             "input": {"body": self.fixture.decode(), "parent_message_id": "trigger"}},
            {"type": "tool_result", "tool_use_id": "inline"},
        ]
        self.other_replies.append({"id": "extra", "body_storage": "inline"})
        with self.assertRaisesRegex(AssertionError, "byte-identically"):
            self.run_cell()
