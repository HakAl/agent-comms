import tests.isolation  # noqa: F401

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_comms.store import Store
from tests.substrate.mcp_stdio_support import call_mcp


class McpListViewTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = Store(self.root / "ledger.sqlite")
        for actor in ("beta", "alpha"):
            self.store.register_agent(actor, actor, "architect", str(self.root / actor), [])
        self.store.register_actor("reader", "human", "Reader")

    def read_views(self, tool, calls):
        messages = [
            {"jsonrpc": "2.0", "id": key, "method": "tools/call",
             "params": {"name": tool, "arguments": args}}
            for key, args in calls.items()
        ]
        messages.append({"jsonrpc": "2.0", "id": "schema", "method": "tools/list", "params": {}})
        env = os.environ.copy()
        env.pop("WAKE_POLICY", None)
        env.pop("WAKE_POLICY_VERSION", None)
        replies = {
            msg["id"]: msg["result"]
            for msg in call_mcp(["--db", str(self.store.db_path), "--actor-id", "alpha"], messages, env)
            if msg.get("id") in calls or msg.get("id") == "schema"
        }
        schema = next(t for t in replies.pop("schema")["tools"] if t["name"] == tool)
        mode = schema["inputSchema"]["properties"]["mode"]
        self.assertEqual(mode["enum"], ["full", "index", "detail"])
        self.assertEqual(mode["default"], "full")
        self.assertIn("target_actor_id", schema["inputSchema"]["properties"])
        self.assertEqual(schema["outputSchema"]["properties"]["result"]["type"], "array")
        return replies

    def rows(self, reply):
        self.assertFalse(reply["isError"], reply)
        rows = reply["structuredContent"]["result"]
        self.assertEqual([json.loads(item["text"]) for item in reply["content"]], rows)
        return rows

    def test_actor_views(self):
        self.store.register_agent("worker", "beta", "worker", str(self.root / "worker"), [], owner="beta")
        with self.store.connection() as conn:
            # A legacy worker registration may retain an unowned architect actor.
            conn.execute("update actors set role = 'architect', owner_actor_id = null where id = 'worker'")
        full = self.store.list_actors()
        replies = self.read_views("list_actors", {
            "legacy": {}, "full": {"mode": "full"}, "index": {"mode": "index"},
            "detail": {"mode": "detail", "target_actor_id": "worker"},
            "unknown": {"mode": "detail", "target_actor_id": " worker "},
        })
        self.assertEqual(self.rows(replies["legacy"]), full)
        self.assertEqual(self.rows(replies["full"]), full)
        keys = ("id", "kind", "display_name", "team", "role")
        self.assertEqual(self.rows(replies["index"]), [{k: actor[k] for k in keys} for actor in full])
        self.assertEqual(self.rows(replies["detail"]), [next(a for a in full if a["id"] == "worker")])
        self.assertEqual(self.rows(replies["unknown"]), [])

    def test_current_status_views(self):
        self.store.register_agent("quiet", "beta", "architect", str(self.root / "quiet"), [])
        summary = "x\0" + "🌱" * 158 + "details"
        with patch("agent_comms.status.utc_now", return_value="2026-01-01T00:00:00+00:00"):
            self.store.post_status("alpha", "old", [])
        with patch("agent_comms.status.utc_now", return_value="2026-01-02T00:00:00+00:00"):
            self.store.post_status("beta", "done", [])
            self.store.post_status("alpha", "first at this time", [])
            latest = self.store.post_status("alpha", summary, ["file.py"], "waiting", "continue")
        full = self.store.list_status()
        replies = self.read_views("list_status", {
            "legacy": {}, "full": {"mode": "full"}, "index": {"mode": "index"},
            "detail": {"mode": "detail", "target_actor_id": "alpha"},
            "absent": {"mode": "detail", "target_actor_id": "quiet"},
            "unknown": {"mode": "detail", "target_actor_id": "unknown"},
        })
        self.assertEqual([r["agent_id"] for r in self.rows(replies["legacy"])], ["alpha", "alpha", "beta"])
        self.assertCountEqual(self.rows(replies["legacy"]), full)
        self.assertCountEqual(self.rows(replies["full"]), full)
        chosen = [next(row for row in full if row["id"] == latest["id"]), full[-1]]
        self.assertEqual(self.rows(replies["detail"]), chosen[:1])
        self.assertEqual(self.rows(replies["index"]), [
            {"id": row["id"], "agent_id": row["agent_id"], "created_at": row["created_at"],
             "summary_preview": row["summary"][:160]} for row in chosen
        ])
        self.assertEqual(self.rows(replies["absent"]), [])
        self.assertEqual(self.rows(replies["unknown"]), [])

    def test_invalid_view_combinations_are_tool_errors(self):
        invalid = {
            "no-target": {"mode": "detail"}, "blank": {"mode": "detail", "target_actor_id": " "},
            "implicit-full": {"target_actor_id": "alpha"}, "index-target": {"mode": "index", "target_actor_id": "alpha"},
            "bad-mode": {"mode": "other"},
        }
        for tool in ("list_actors", "list_status"):
            replies = self.read_views(tool, invalid)
            for key in invalid:
                with self.subTest(tool=tool, case=key):
                    self.assertTrue(replies[key]["isError"], replies[key])
