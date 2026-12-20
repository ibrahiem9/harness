"""No account credentials or model requests. Fake native CLIs exercise the actual PTY."""
import importlib.util
import json
import os
from pathlib import Path
import pty
import select
import signal
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
from harness_cli import chat


def failure(**extra):
    return {"hook_event_name": "StopFailure", "session_id": "s", "error": "rate_limit",
            "last_assistant_message": "You've hit your individual spend limit · your session limit resets 1:40am (UTC)", **extra}


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def append(self, path, value):
        with path.open("a") as stream:
            stream.write(json.dumps(value) + "\n")

    def start(self):
        transcript = self.path / "claude.jsonl"
        self.append(self.path / "events.jsonl", {
            "hook_event_name": "SessionStart", "session_id": "s", "cwd": str(self.path),
            "transcript_path": str(transcript), "permission_mode": "plan", "transcript_offset": 0})
        return chat.Watcher(self.path, self.path), transcript

    def test_quota_is_structured_and_specific(self):
        self.assertTrue(chat.quota_failure(failure()))
        self.assertFalse(chat.quota_failure(failure(error="authentication_failed")))
        self.assertFalse(chat.quota_failure(failure(last_assistant_message="429 Too Many Requests")))
        self.assertFalse(chat.quota_failure(failure(agent_id="child")))
        self.assertFalse(chat.quota_failure(failure(hook_event_name="PostToolUse")))
        self.assertFalse(chat.quota_failure({"type": "assistant", "message": {"content": "You've hit your session limit"}}))
        self.assertTrue(chat.quota_failure({"type": "assistant", "isApiErrorMessage": True,
                         "error": "rate_limit", "message": {"content": [{"type": "text", "text": "You've hit your session limit"}]}}))

    def test_partial_journal_line_is_retained(self):
        target = self.path / "events"
        target.write_bytes(b'{"a":')
        journal = chat.Journal(target)
        self.assertEqual(journal.read(), [])
        with target.open("ab") as stream:
            stream.write(b'1}\n')
        self.assertEqual(journal.read(), [{"a": 1}])
        self.assertEqual(journal.read(), [])

    def test_existing_error_not_replayed_on_resume(self):
        watcher, transcript = self.start()
        self.append(transcript, {"type": "assistant", "isApiErrorMessage": True,
                               "error": "rate_limit", "message": {"content": "You've hit your session limit"}})
        events = self.path / "events.jsonl"
        event = json.loads(events.read_text())
        event["transcript_offset"] = transcript.stat().st_size
        events.write_text(json.dumps(event) + "\n")
        self.assertIsNone(watcher.poll())
        self.append(transcript, {"type": "assistant", "isApiErrorMessage": True,
                               "error": "rate_limit", "message": {"content": "You've hit your session limit"}})
        self.assertIsNotNone(watcher.poll())

    def test_subagents_cannot_change_cwd_or_trigger_fallback(self):
        watcher, _ = self.start()
        self.append(self.path / "events.jsonl", failure(agent_id="child", cwd="/wrong"))
        self.assertIsNone(watcher.poll())
        self.assertEqual(watcher.cwd, str(self.path))

    def test_permission_mode_and_uncertain_operations_survive_failure(self):
        watcher, _ = self.start()
        events = self.path / "events.jsonl"
        self.append(events, {"hook_event_name": "PreToolUse", "session_id": "s", "tool_use_id": "write1", "tool_name": "Bash"})
        self.append(events, failure())
        self.assertIsNotNone(watcher.poll())
        self.assertEqual(watcher.pending, {"write1": "Bash"})
        self.assertEqual(watcher.mode, "plan")
        self.append(events, {"hook_event_name": "PostToolUseFailure", "session_id": "s", "tool_use_id": "write1"})
        watcher.poll()
        self.assertEqual(watcher.pending, {})

    def test_cancel_suppresses_until_new_user_request(self):
        watcher, _ = self.start()
        self.append(self.path / "events.jsonl", failure())
        watcher.suppressed = True
        self.assertIsNone(watcher.poll())
        self.append(self.path / "events.jsonl", {"hook_event_name": "UserPromptSubmit", "session_id": "s"})
        self.assertIsNone(watcher.poll())
        self.append(self.path / "events.jsonl", failure())
        self.assertIsNotNone(watcher.poll())

    def test_buffered_prompt_cannot_undo_later_cancel(self):
        watcher, _ = self.start()
        watcher.suppressed = True
        watcher.cancelled_at = 20
        self.append(self.path / "events.jsonl", {"hook_event_name": "UserPromptSubmit", "session_id": "s", "time": 10})
        self.append(self.path / "events.jsonl", failure())
        self.assertIsNone(watcher.poll())

    def test_new_prompt_skips_older_transcript_quota(self):
        watcher, transcript = self.start()
        self.append(transcript, {"type": "assistant", "isApiErrorMessage": True,
                               "error": "rate_limit", "message": {"content": "You've hit your limit"}})
        self.append(self.path / "events.jsonl", {"hook_event_name": "UserPromptSubmit", "session_id": "s",
                    "transcript_offset": transcript.stat().st_size, "time": 10})
        self.assertIsNone(watcher.poll())

    def test_handoff_keeps_request_and_tool_results_without_thinking(self):
        watcher, transcript = self.start()
        self.append(transcript, {"uuid": "1", "type": "user", "message": {"content": "Keep Rule A; implement the remaining task."}})
        self.append(transcript, {"uuid": "2", "parentUuid": "1", "type": "assistant", "message": {"content": [
            {"type": "thinking", "thinking": "PRIVATE REASONING"},
            {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "touch done"}}]}})
        self.append(transcript, {"uuid": "3", "parentUuid": "2", "type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t", "content": "completed once"}]}})
        # A stale branch must not leak into the active branch.
        self.append(transcript, {"uuid": "abandoned", "parentUuid": "1", "type": "assistant", "message": {"content": "ABANDONED"}})
        self.append(transcript, {"uuid": "4", "parentUuid": "3", "type": "assistant", "isApiErrorMessage": True, "message": {"content": "quota"}})
        watcher.poll()
        overview, history = chat.write_transfer(self.path, dict(backend="claude", native_session=watcher.session_id, cwd=watcher.cwd, transcript_path=str(watcher.transcript.path)))
        body = history.read_text()
        self.assertIn("Keep Rule A", body)
        self.assertIn("completed once", body)
        self.assertNotIn("PRIVATE REASONING", body)
        self.assertNotIn("ABANDONED", body)
        self.assertEqual(overview.stat().st_mode & 0o777, 0o600)

    def test_native_launch_does_not_inherit_api_credentials(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "secret", "OPENAI_API_KEY": "secret",
                                     "ANTHROPIC_BASE_URL": "https://proxy", "CODEX_API_KEY": "secret",
                                     "HARNESS_PROFILE": "glm"}):
            env = chat.native_environment()
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("CODEX_API_KEY", env)
        self.assertEqual(env["HARNESS_PROFILE"], "native")


FAKE = r'''#!/usr/bin/env python3
import json, os, pathlib, signal, subprocess, sys, time
name = pathlib.Path(sys.argv[0]).name
root = pathlib.Path(os.environ["FAKE_ROOT"])
scenario = os.environ.get("FAKE_SCENARIO", "quota")
if sys.argv[1:3] == ["auth", "status"]:
    print(json.dumps({"authMethod":"claude.ai", "apiProvider":"firstParty"})); sys.exit(0)
if sys.argv[1:3] == ["login", "status"]:
    print("Logged in using ChatGPT"); sys.exit(0)
if name == "harness":
    (root / "mcp-cwd").write_text(sys.argv[-1]); sys.exit(0)
if name == "codex":
    assert (root / "claude-stopped").exists(), "Claude was still alive"
    with (root / "codex-starts").open("a") as f: f.write("start\n")
    (root / "codex-args").write_text(json.dumps(sys.argv))
    print("CODEX CONTINUED"); sys.exit(0)
settings = json.loads(pathlib.Path(sys.argv[sys.argv.index("--settings")+1]).read_text())
transcript = root / "transcript.jsonl"
transcript.write_text(json.dumps({"uuid":"one", "type":"user", "message":{"content":"Continue my task"}})+"\n")
def hook(event, **extra):
    data = {"hook_event_name":event, "session_id":"s", "cwd":str(root), "transcript_path":str(transcript), **extra}
    cmd = settings["hooks"][event][0]["hooks"][0]["command"]
    subprocess.run(cmd, shell=True, input=json.dumps(data), text=True, check=True)
def stop(*_):
    (root / "claude-stopped").write_text("yes"); sys.exit(0)
signal.signal(signal.SIGTERM, stop)
if scenario == "plan":
    hook("SessionStart")  # native SessionStart omits permission_mode
else:
    hook("SessionStart", permission_mode="default")
print("CLAUDE STARTED", flush=True)
if scenario == "normal": stop()
time.sleep(.4)
if scenario == "cancel":
    # terminal driver turns Ctrl-C into SIGINT; then remain idle and emit quota
    signal.signal(signal.SIGINT, lambda *_: None)
    print("READY TO CANCEL", flush=True); time.sleep(1)
if scenario == "background": hook("PreToolUse", tool_use_id="bg", tool_name="Agent", tool_input={"run_in_background":True})
hook("StopFailure", error="authentication_failed" if scenario == "auth" else "rate_limit",
     last_assistant_message="You've hit your individual spend limit")
if scenario in ("quota_exit", "api_quota_exit"): stop()
if scenario in ("cancel", "auth", "background"): time.sleep(1); stop()
while True: time.sleep(.1)
'''


class TerminalTests(unittest.TestCase):
    def run_scenario(self, scenario):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "bin").mkdir()
            for name in ("claude", "codex", "harness"):
                target = root / "bin" / name
                target.write_text(FAKE)
                target.chmod(0o700)
            (root / "mcp.yaml").write_text(json.dumps({"servers": {"scoped": {
                "type": "stdio", "scope": "local", "cwd": str(root),
                "command": "example-mcp", "args": []}}}))
            master, slave = pty.openpty()
            original = termios.tcgetattr(slave)
            env = {**os.environ, "HOME": str(root), "CODEX_HOME": str(root / ".codex"), "HARNESS_HOME": str(root), "FAKE_ROOT": str(root), "PYTHONPATH": str(ROOT / "src"),
                   "FAKE_SCENARIO": scenario, "HARNESS_PROFILE": "native",
                   "PATH": str(root / "bin") + ":" + str(Path(sys.executable).parent) + ":" + os.environ["PATH"]}
            command = [sys.executable, str(ROOT / "src" / "harness_cli" / "chat.py"), "task"]
            if scenario == "plan": command.append("--plan")
            if scenario == "api_quota_exit":
                (root / "providers.yaml").write_text(json.dumps({
                    "providers": {"example": {"anthropic_base_url": "https://example.invalid",
                                               "env_key": "EXAMPLE_TOKEN"}},
                    "profiles": {"api": {"provider": "example", "model": "example"}}}))
                command.extend(["--profile", "api"])
                env["EXAMPLE_TOKEN"] = "test-key"
            proc = subprocess.Popen(command,
                                    stdin=slave, stdout=slave, stderr=slave, env=env, cwd=root,
                                    start_new_session=True)
            output = b""
            try:
                until = time.monotonic() + 12
                sent = False
                while proc.poll() is None and time.monotonic() < until:
                    if select.select([master], [], [], .1)[0]:
                        output += os.read(master, 65536)
                    if scenario == "terminate" and b"CLAUDE STARTED" in output and not sent:
                        proc.terminate(); sent = True
                    if scenario == "cancel" and b"READY TO CANCEL" in output and not sent:
                        os.write(master, b"\x03"); sent = True
                self.assertIsNotNone(proc.poll(), output.decode(errors="replace"))
                self.assertEqual(proc.returncode, 130 if scenario == "terminate" else 0, output.decode(errors="replace"))
                restored = termios.tcgetattr(slave)
                if sys.platform == "darwin":
                    # BSD sets PENDIN when canonical input is restored. It is a
                    # transient retyping flag, not a user terminal-mode change.
                    restored[3] &= ~termios.PENDIN
                    original[3] &= ~termios.PENDIN
                self.assertEqual(restored, original)
                starts = (root / "codex-starts").read_text() if (root / "codex-starts").exists() else ""
                args = json.loads((root / "codex-args").read_text()) if starts else []
                if scenario in ("quota", "plan", "quota_exit"):
                    self.assertEqual(starts, "start\n")
                    self.assertTrue(any(arg.startswith("mcp_servers.scoped=") for arg in args))
                    self.assertIn("read-only" if scenario == "plan" else "workspace-write", args)
                    self.assertIn("never" if scenario == "plan" else "on-request", args)
                    self.assertIn('forced_login_method="chatgpt"', args)
                else:
                    self.assertEqual(starts, "")
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=8)
                os.close(master); os.close(slave)

    def test_quota_switches_once_after_claude_stops(self): self.run_scenario("quota")
    def test_plan_mode_stays_read_only(self): self.run_scenario("plan")
    def test_normal_exit_does_not_switch(self): self.run_scenario("normal")
    def test_auth_error_does_not_switch(self): self.run_scenario("auth")
    def test_cancel_does_not_switch(self): self.run_scenario("cancel")
    def test_background_work_does_not_switch(self): self.run_scenario("background")
    def test_quota_exit_still_switches(self): self.run_scenario("quota_exit")
    def test_api_quota_does_not_switch_to_native_codex(self): self.run_scenario("api_quota_exit")
    def test_termination_restores_terminal_and_stops_child(self): self.run_scenario("terminate")




class PortableResourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="harness resources ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.resources = ROOT / "src" / "harness_cli" / "resources"
        self.env = {**os.environ, "HOME": str(self.root),
                    "HARNESS_HOME": str(self.root / "configuration"),
                    "HARNESS_STATE_DIR": str(self.root / "runtime state"),
                    "HARNESS_RESOURCE_DIR": str(self.resources)}

    def test_handoff_reads_do_not_create_state_and_write_uses_state_directory(self):
        helper = ["bash", str(self.resources / "bin" / "handoff")]
        result = subprocess.run([*helper, "current", str(self.root)], env=self.env,
                                text=True, capture_output=True, check=True)
        self.assertIn("runtime state/handoffs", result.stdout)
        self.assertFalse((self.root / "runtime state").exists())
        subprocess.run([*helper, "write", str(self.root)], input="# Goal\nContinue task", env=self.env,
                       text=True, capture_output=True, check=True)
        result = subprocess.run([*helper, "show", str(self.root)], env=self.env,
                                text=True, capture_output=True, check=True)
        self.assertIn("Continue task", result.stdout)

    def test_memsync_check_is_nonmutating_for_missing_destination(self):
        from harness_cli import memory
        project = self.root / "project"
        project.mkdir()
        data = self.root / "durable knowledge"
        with patch.object(memory, "DATA", data):
            canonical = memory.project_path(project)
        canonical.mkdir(parents=True)
        (canonical / "MEMORY.md").write_text("durable fact")
        native = self.root / "native-memory"
        mapping = self.root / "mapping.json"
        mapping.write_text(json.dumps([{"project": str(project), "directory": str(native)}]))
        command = [sys.executable, str(self.resources / "bin" / "memsync"), "--map", str(mapping)]
        env = {**self.env, "HARNESS_DATA_DIR": str(data), "PYTHONPATH": str(ROOT / "src")}
        result = subprocess.run([*command, "--check"], env=env, capture_output=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertFalse(native.exists())
        subprocess.run(command, env=env, check=True, capture_output=True)
        self.assertEqual((native / "MEMORY.md").read_text(), "durable fact")
        subprocess.run([*command, "--check"], env=env, check=True, capture_output=True)

    def test_context_budget_is_disabled_by_default(self):
        result = subprocess.run(["bash", str(self.resources / "hooks/context-budget.sh")],
                                env=self.env, input='{"hook_event_name":"PreCompact"}',
                                text=True, capture_output=True, check=True)
        self.assertEqual(result.stdout, "")
        self.assertFalse((self.root / "runtime state").exists())

    def test_chat_resolves_custom_executable_in_path_with_spaces(self):
        binary = self.root / "custom agent"
        binary.write_text("#!/bin/sh\nexit 0\n")
        binary.chmod(0o700)
        (self.root / "harness.yaml").write_text(json.dumps({"binaries": {"cursor": str(binary)}}))
        with patch.object(chat, "CONFIG", self.root):
            self.assertEqual(chat.cli_executable("cursor"), str(binary))

    def test_shell_wrappers_keep_arguments_literal(self):
        binary = self.root / "harness"
        binary.write_text("#!/usr/bin/env python3\nimport json,sys\nprint(json.dumps(sys.argv[1:]))\n")
        binary.chmod(0o700)
        env = {**self.env, "PATH": str(self.root) + ":" + str(Path(sys.executable).parent) + ":" + os.environ["PATH"]}
        result = subprocess.run(["bash", "-c", 'source "$1"; codex "$2"', "bash",
                                 str(self.resources / "shell/harness.sh"), "spaces; $(unsafe)"],
                                env=env, text=True, capture_output=True, check=True)
        self.assertEqual(json.loads(result.stdout), ["run", "codex", "spaces; $(unsafe)"])


if __name__ == "__main__":
    unittest.main()
