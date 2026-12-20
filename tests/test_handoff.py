"""Session handoff CLI + 75% context-budget hooks."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import re

ROOT = Path(__file__).resolve().parents[1]
from harness_cli import core as harness
from harness_cli.paths import RESOURCES


def run(args, env, stdin="", cwd=None, check=True):
    return subprocess.run(args, input=stdin, text=True, capture_output=True,
                          env=env, cwd=cwd or env["HARNESS_HOME"], check=check)


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.cwd = self.home / "work"
        self.cwd.mkdir()
        self.env = {**os.environ, "HARNESS_HOME": str(self.home), "HARNESS_CONTEXT_BUDGET_ENABLED": "1"}
        self.handoff = str(RESOURCES / "bin/handoff")
        self.budget = ["bash", str(RESOURCES / "hooks/context-budget.sh")]
        self.pointer = ["bash", str(RESOURCES / "hooks/session-start/handoff-pointer.sh")]
        self.status = ["bash", str(RESOURCES / "hooks/statusline.sh")]

    def tearDown(self):
        self.temp.cleanup()

    def test_write_show_clear(self):
        out = run([self.handoff, "write", str(self.cwd)], self.env, "# Session handoff\n\n## Remaining\n\n- next\n")
        path = Path(out.stdout.strip())
        self.assertTrue(path.is_file())
        self.assertIn("next", run([self.handoff, "show", str(self.cwd)], self.env).stdout)
        run([self.handoff, "clear", str(self.cwd)], self.env)
        gone = run([self.handoff, "show", str(self.cwd)], self.env, check=False)
        self.assertNotEqual(gone.returncode, 0)

    def test_session_start_injects_current(self):
        run([self.handoff, "write", str(self.cwd)], self.env, "RESUME_MARKER\n")
        payload = json.dumps({"hook_event_name": "SessionStart", "cwd": str(self.cwd)})
        ctx = json.loads(run(self.pointer, self.env, payload).stdout)
        self.assertIn("RESUME_MARKER", ctx["hookSpecificOutput"]["additionalContext"])

    def test_session_start_silent_without_handoff(self):
        payload = json.dumps({"hook_event_name": "SessionStart", "cwd": str(self.cwd)})
        out = run(self.pointer, self.env, payload)
        self.assertEqual(out.stdout, "")

    def test_claude_precompact_blocks_and_snapshots(self):
        payload = json.dumps({"hook_event_name": "PreCompact", "cwd": str(self.cwd)})
        out = run(self.budget, self.env, payload, check=False)
        self.assertEqual(out.returncode, 2)
        body = json.loads(out.stdout)
        self.assertEqual(body["decision"], "block")
        shown = run([self.handoff, "show", str(self.cwd)], self.env).stdout
        self.assertIn("Session handoff (snapshot)", shown)

    def test_cursor_precompact_warns(self):
        payload = json.dumps({"hook_event_name": "preCompact", "cwd": str(self.cwd), "context_usage_percent": 90})
        out = run(self.budget, self.env, payload)
        self.assertEqual(out.returncode, 0)
        self.assertIn("user_message", json.loads(out.stdout))

    def test_stop_followup_when_over_and_unwritten(self):
        payload = json.dumps({"hook_event_name": "Stop", "cwd": str(self.cwd),
                              "context_window": {"used_percentage": 80}, "status": "completed"})
        out = json.loads(run(self.budget, self.env, payload).stdout)
        self.assertIn("handoff write", out["followup_message"])
        self.assertEqual(out["decision"], "block")
        again = run(self.budget, self.env, payload)
        self.assertEqual(again.stdout, "")

    def test_stop_silent_after_write(self):
        run([self.handoff, "write", str(self.cwd)], self.env, "done\n")
        payload = json.dumps({"hook_event_name": "Stop", "cwd": str(self.cwd),
                              "context_window": {"used_percentage": 80}, "status": "completed"})
        out = run(self.budget, self.env, payload)
        self.assertEqual(out.stdout, "")

    def test_statusline_stamps_over(self):
        payload = json.dumps({"cwd": str(self.cwd), "model": {"display_name": "Grok"},
                              "context_window": {"used_percentage": 75}})
        text = run(self.status, self.env, payload).stdout
        self.assertIn("HANDOFF", text)
        slug = re.sub(r"[^A-Za-z0-9]", "-", str(self.cwd))
        self.assertTrue((self.home / "state/handoffs" / slug / ".over").is_file())

    def test_hook_wiring(self):
        claude = harness.hook_groups({"hooks": {"timeout": 5, "context_budget": True}}, True)
        codex = harness.hook_groups({"hooks": {"timeout": 5, "context_budget": True}}, False)
        self.assertIn("PreCompact", claude)
        self.assertNotIn("PreCompact", codex)
        self.assertTrue(any("handoff-pointer.sh" in g["hooks"][0]["command"] for g in claude["SessionStart"]))
        cursor = harness.cursor_hooks({"hooks": {"context_budget": True}})["hooks"]
        self.assertIn("preCompact", cursor)
        self.assertEqual(cursor["stop"][0]["loop_limit"], 1)


if __name__ == "__main__":
    unittest.main()
