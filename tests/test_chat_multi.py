"""Native launch/resume and cross-CLI transfer, without inference or real account access."""
import importlib.util
import json
import io
import os
from pathlib import Path
import pty
import select
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
from harness_cli import chat, core


class NativeTests(unittest.TestCase):
    def setUp(self):
        self.config = tempfile.TemporaryDirectory()
        self.addCleanup(self.config.cleanup)
        config = patch.object(core, "HARNESS", Path(self.config.name))
        config.start()
        self.addCleanup(config.stop)
        executable = patch.object(core, "executable", side_effect=lambda name, config: chat.EXECUTABLES[name])
        executable.start()
        self.addCleanup(executable.stop)
        resolver = patch.object(chat, "cli_executable", side_effect=lambda name: chat.EXECUTABLES[name])
        resolver.start()
        self.addCleanup(resolver.stop)

    def test_grok_shortcut_and_existing_prompt_syntax(self):
        for words, expected in [
            (["grok"], ("cursor", "cursor-grok-4.6-high", None)),
            (["grok", "explain", "this"], ("cursor", "cursor-grok-4.6-high", "explain this")),
            (["--plan", "grok", "task"], ("cursor", "cursor-grok-4.6-high", "task")),
            (["grok", "--model", "custom", "task"], ("cursor", "custom", "task")),
            (["grok", "--resume", "native-id"], ("cursor", "cursor-grok-4.6-high", None)),
            (["grok this code"], (None, None, "grok this code")),
            (["claude", "--model", "opus", "grok"], ("claude", "opus", "grok")),
        ]:
            with self.subTest(words=words):
                _, args = chat.parse_args(words)
                self.assertEqual((args.cli, args.model, args.prompt), expected)

    def test_resolve_target_maps_providers_to_cli_and_default_model(self):
        self.assertEqual(chat.resolve_target(["grok"]), ("cursor", "cursor-grok-4.6-high"))
        self.assertEqual(chat.resolve_target(["grok", "other-grok"]), ("cursor", "other-grok"))
        self.assertEqual(chat.resolve_target(["codex"]), ("codex", None))
        self.assertEqual(chat.resolve_target(["claude"]), ("claude", None))
        self.assertEqual(chat.resolve_target(["cursor"]), ("cursor", None))
        self.assertEqual(chat.resolve_target(["cursor", "composer-2.5"]), ("cursor", "composer-2.5"))
        self.assertEqual(chat.resolve_target(["opencode"]), ("opencode", None))
        self.assertEqual(chat.resolve_target(["cursor-agent"]), ("cursor", None))
        self.assertIsNone(chat.resolve_target([]))
        self.assertIsNone(chat.resolve_target(["nonsense"]))

    def test_configured_profile_shortcut_and_explicit_legacy_profile(self):
        profiles = {"deepseek": {"cli": "codex"}, "older": {}, "codex": {"cli": "claude"}}
        _, args = chat.parse_args(["deepseek", "--model", "custom", "explain this"], profiles)
        self.assertEqual((args.cli, args.profile, args.model, args.prompt),
                         ("codex", "deepseek", "custom", "explain this"))
        _, args = chat.parse_args(["codex", "--profile", "older"], profiles)
        self.assertEqual((args.cli, args.profile), ("codex", "older"))
        self.assertEqual(chat.resolve_target(["codex"], profiles), ("codex", None))
        self.assertEqual(chat.resolve_target(["deepseek"], profiles), ("codex", None))
        with self.assertRaises(SystemExit):
            chat.parse_args(["older"], profiles)

    def test_dry_run_resume_uses_saved_profile_without_writes_or_credentials(self):
        root = Path(self.config.name)
        saved = root / "state" / "chat" / "hs-test" / "state.json"
        saved.parent.mkdir(parents=True)
        saved.write_text(json.dumps({"backend": "codex", "profile": "deepseek"}))
        before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
        output = io.StringIO()
        with patch.object(core, "active_profile", return_value="other"), patch.object(core, "launch_args") as launch, patch("sys.stdout", output):
            self.assertEqual(chat.main(["--resume", "hs-test", "--dry-run"], harness=root), 0)
        self.assertIn("profile: deepseek", output.getvalue())
        launch.assert_not_called()
        self.assertEqual(before, {path: path.read_bytes() for path in root.rglob("*") if path.is_file()})

    def test_api_profile_auth_does_not_probe_subscription(self):
        with patch.object(chat, "check_auth") as native_auth, patch.object(chat.shutil, "which", return_value="codex"):
            chat.check_profile_auth("codex", {"HARNESS_PROFILE": "deepseek"})
            native_auth.assert_not_called()
            chat.check_profile_auth("codex", {"HARNESS_PROFILE": "native"})
            native_auth.assert_called_once()

    def test_options_can_precede_prompt(self):
        _, args = chat.parse_args(["cursor", "composer-2.5", "--plan", "Reply OK"])
        self.assertEqual(args.cli, "cursor")
        self.assertEqual(args.prompt, "Reply OK")
        self.assertTrue(args.plan)

    def test_positional_provider_model_and_legacy_prompt(self):
        _, args = chat.parse_args(["cursor", "grok-available", "--resume", "native-id"])
        self.assertEqual((args.cli, args.model, args.resume), ("cursor", "grok-available", "native-id"))
        _, args = chat.parse_args(["original task", "--model", "opus"])
        self.assertEqual((args.cli, args.model, args.prompt), (None, "opus", "original task"))
        _, args = chat.parse_args(["opencode", "provider/model", "do the task"])
        self.assertEqual(args.prompt, "do the task")

    def test_every_cli_resumes_native_id_with_requested_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            for cli in chat.EXECUTABLES:
                with self.subTest(cli=cli), patch.object(chat.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"", b"")):
                    state = dict(backend=cli, native_session="native-id", model="chosen", cwd=tmp, plan=True)
                    cmd = chat.launch_command(state, run, run, {}, "task")
                    self.assertEqual(cmd[0], chat.EXECUTABLES[cli])
                    self.assertIn("native-id", cmd)
                    self.assertEqual(cmd[cmd.index("--model") + 1], "chosen")
                    self.assertIn({"claude": "--resume", "codex": "resume", "cursor": "--resume", "opencode": "--session"}[cli], cmd)
                    self.assertNotIn("--force", cmd)
                    self.assertNotIn("--auto", cmd)

    def test_scoped_mcp_secrets_reach_native_child_without_entering_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "mcp.yaml").write_text(json.dumps({"servers": {
                "scoped": {"type": "stdio", "scope": "local", "cwd": tmp,
                           "command": "example-mcp", "env": {"SERVER_TOKEN": "${EXAMPLE_TOKEN}"}},
                "elsewhere": {"type": "stdio", "scope": "local", "cwd": str(run / "other"),
                              "command": "other-mcp", "env": {"OTHER_TOKEN": "${MISSING_TOKEN}"}}}}))
            for cli in ("codex", "opencode"):
                with self.subTest(cli=cli), patch.object(core, "HARNESS", run), patch("harness_cli.core.load_secrets", return_value={"EXAMPLE_TOKEN": "private-token-value"}):
                    env = {"OPENCODE_CONFIG_CONTENT": json.dumps({"theme": "custom", "mcp": {"existing": {"enabled": False}}})}
                    with patch.dict(os.environ, env):
                        command = chat.launch_command(dict(backend=cli, cwd=tmp), run, run, env)
                    self.assertNotIn("private-token-value", json.dumps(command))
                    self.assertNotIn("OTHER_TOKEN", env)
                    if cli == "codex":
                        self.assertEqual(env["SERVER_TOKEN"], "private-token-value")
                        self.assertIn("env_vars", json.dumps(command))
                    else:
                        content = json.loads(env["OPENCODE_CONFIG_CONTENT"])
                        self.assertEqual(content["theme"], "custom")
                        self.assertEqual(content["mcp"]["existing"], {"enabled": False})
                        self.assertEqual(content["mcp"]["scoped"]["environment"]["SERVER_TOKEN"], "private-token-value")
                        self.assertNotIn("elsewhere", content["mcp"])
                        self.assertNotIn("SERVER_TOKEN", env)

    def test_native_models_are_not_forced_when_unspecified(self):
        with tempfile.TemporaryDirectory() as tmp:
            cmd = chat.launch_command(dict(backend="cursor", native_session="id", cwd=tmp), Path(tmp), Path(tmp), {})
            self.assertNotIn("--model", cmd)

    def test_no_hook_never_guesses_another_process_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            state = dict(backend="opencode", native_session=None, cwd=tmp)
            observer = chat.NativeSession("opencode", path, state, path / "state.json")
            observer.poll(final=True)
            self.assertIsNone(state["native_session"])

    def test_native_identity_change_discards_previous_transcript(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            state = dict(backend="cursor", native_session="old", cwd=tmp, transcript_path="old.jsonl", history=["previous-task.json"])
            (path / "native.json").write_text(json.dumps(dict(session_id="new", transcript_path=None)))
            chat.NativeSession("cursor", path, state, path / "state.json").poll()
            self.assertEqual(state['native_session'], 'new')
            self.assertNotIn('transcript_path', state)
            self.assertEqual(state['history'], [])

    def test_cursor_export_retains_full_text_and_omits_reasoning(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cursor.jsonl"
            path.write_text(json.dumps({"role": "user", "message": {"content": [{"type": "text", "text": "request"}]}}) + "\n" +
                            json.dumps({"role": "assistant", "message": {"content": [{"type": "thinking", "text": "PRIVATE"},
                                {"type": "text", "text": "x" * 200000}, {"type": "tool_use", "name": "shell", "input": {"command": "done"}}]}}) + "\n")
            state = dict(backend="cursor", native_session="id", cwd=tmp, transcript_path=str(path), history=[])
            overview, history = chat.write_transfer(Path(tmp), state)
            content = history.read_text()
            self.assertIn("x" * 200000, content)
            self.assertNotIn("PRIVATE", content)
            self.assertIn("omit tool results", overview.read_text())
            self.assertEqual(history.stat().st_mode & 0o777, 0o600)

    def test_codex_projection_filters_reasoning_and_abandoned_turns(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = sqlite3.connect(Path(tmp) / "thread_history_1.sqlite")
            db.executescript("CREATE TABLE thread_turns (thread_id TEXT,turn_id TEXT); "
                             "CREATE TABLE thread_items (thread_id TEXT,turn_id TEXT,item_json TEXT,rollout_ordinal INTEGER);")
            db.execute("INSERT INTO thread_turns VALUES ('id','active')")
            for n, (turn, item) in enumerate([
                ("active", {"type": "userMessage", "content": [{"type": "text", "text": "task"}]}),
                ("active", {"type": "reasoning", "content": "PRIVATE"}),
                ("abandoned", {"type": "agentMessage", "text": "WRONG BRANCH"}),
                ("active", {"type": "commandExecution", "aggregatedOutput": "completed"}),
            ]):
                db.execute("INSERT INTO thread_items VALUES (?,?,?,?)", ("id", turn, json.dumps(item), n))
            db.commit(); db.close()
            with patch.dict(os.environ, {"CODEX_HOME": tmp}):
                records = chat.recover_records(dict(backend="codex", native_session="id", cwd=tmp))
            text = json.dumps(records)
            self.assertIn("completed", text)
            self.assertNotIn("PRIVATE", text)
            self.assertNotIn("WRONG BRANCH", text)

    def test_opencode_revert_and_reasoning_are_not_transferred(self):
        data = {"info": {"revert": {"messageID": "msg_3"}}, "messages": [
            {"info": {"id": "msg_1", "role": "user"}, "parts": [{"type": "text", "text": "request"}]},
            {"info": {"id": "msg_2", "role": "assistant"}, "parts": [{"type": "reasoning", "text": "PRIVATE"},
                {"type": "tool", "state": {"status": "completed", "output": "done"}}]},
            {"info": {"id": "msg_3", "role": "user"}, "parts": [{"type": "text", "text": "ABANDONED"}]}]}
        with patch.object(chat.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, json.dumps(data), "")):
            records = chat.recover_records(dict(backend="opencode", native_session="ses_id", cwd="/tmp"))
        text = json.dumps(records)
        self.assertIn("done", text)
        self.assertNotIn("PRIVATE", text)
        self.assertNotIn("ABANDONED", text)

    def test_transfer_accumulates_previous_cli_legs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            old = path / "previous.json"
            old.write_text(json.dumps([{"role": "user", "content": "original request"}]))
            with patch.object(chat, "recover_records", return_value=[{"role": "assistant", "content": "second leg"}]):
                _, history = chat.write_transfer(path, dict(backend="codex", native_session="id", cwd=tmp, history=[str(old)]))
            self.assertEqual(len(json.loads(history.read_text())), 2)


FAKE_NATIVE = r'''#!/usr/bin/env python3
import json,os,pathlib,signal,subprocess,sys,time,uuid
root=pathlib.Path(os.environ['FAKE_ROOT'])
cli=pathlib.Path(sys.argv[0]).name
if sys.argv[1:3]==['auth','status']:

 if os.environ.get('FAKE_DENY_NATIVE_AUTH'):sys.exit(1)
 print(json.dumps(dict(authMethod='claude.ai',apiProvider='firstParty')));sys.exit()
if sys.argv[1:3]==['login','status']:

 if os.environ.get('FAKE_DENY_NATIVE_AUTH'):sys.exit(1)
 print('Logged in using ChatGPT');sys.exit()
if cli=='harness':sys.exit()
if '--model' in sys.argv and sys.argv[sys.argv.index('--model')+1]=='invalid-model':sys.exit(2)
if sys.argv[1:]==['status']:
 print('Logged in as: test@example.com');sys.exit()
if cli=='opencode' and sys.argv[1:3]==['session','list']:
 p=root/'opencode-sessions.json';print(p.read_text() if p.exists() else '[]');sys.exit()
cli='cursor' if cli=='cursor-agent' else cli
ident=None
for flag in ['--resume','resume','--session']:
 if flag in sys.argv:ident=sys.argv[sys.argv.index(flag)+1]
ident=ident or str(uuid.uuid4())
run=pathlib.Path(os.environ['HARNESS_CHAT_RUN'])
transcript=root/(ident+'.jsonl')
if os.environ.get('FAKE_EMPTY_TRANSCRIPT'):
 transcript.write_text('')
elif cli=='codex':
 transcript.write_text(json.dumps(dict(type='response_item',payload=dict(type='message',role='user',content=[dict(type='input_text',text='original user request')])) )+'\n')
else:
 transcript.write_text(json.dumps(dict(uuid='one',type='user',role='user',message=dict(content=[dict(type='text',text='original user request')])) )+'\n')
if os.environ.get('FAKE_SKIP_HOOK'):
 pass  # Codex/Cursor fire their session hook only on the first prompt
elif cli=='claude':
 settings=json.loads(pathlib.Path(sys.argv[sys.argv.index('--settings')+1]).read_text())
 command=settings['hooks']['SessionStart'][0]['hooks'][0]['command']
 subprocess.run(command,shell=True,input=json.dumps(dict(hook_event_name='SessionStart',session_id=ident,cwd=str(root),transcript_path=str(transcript))),text=True,check=True)
else:
 command=[sys.executable,os.environ['CHAT_SCRIPT'],'--record-native-hook',cli,str(run)]
 subprocess.run(command,input=json.dumps(dict(session_id=ident,conversation_id=ident,cwd=str(root),transcript_path=str(transcript))),text=True,check=True)
if cli=='opencode':
 (root/'opencode-sessions.json').write_text(json.dumps([dict(id=ident,directory=str(root))]))
with (root/'launches.jsonl').open('a') as f:f.write(json.dumps(dict(cli=cli,id=ident,args=sys.argv,profile=os.environ.get('HARNESS_PROFILE'),credential=bool(os.environ.get('EXAMPLE_API_KEY'))))+'\n')
def stop(*_):
 with (root/'stopped').open('a') as f:f.write(cli+'\n')
 sys.exit()
signal.signal(signal.SIGTERM,stop)
print('FAKE_READY '+cli+' '+ident,flush=True)
for line in sys.stdin:
 if line.strip()=='exit':stop()
'''


class NativePTYTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "bin").mkdir()
        for name in ("claude", "codex", "cursor-agent", "opencode", "harness"):
            path = self.root / "bin" / name
            path.write_text(FAKE_NATIVE); path.chmod(0o700)
        self.env = {**os.environ, "HOME": str(self.root), "HARNESS_HOME": str(self.root),
                    "FAKE_ROOT": str(self.root), "PYTHONPATH": str(ROOT / "src"), "CHAT_SCRIPT": str(ROOT / "src" / "harness_cli" / "chat.py"),
                    "CODEX_HOME": str(self.root / ".codex"),
                    "PATH": str(self.root / "bin") + ":" + str(Path(sys.executable).parent) + ":" + os.environ["PATH"]}
        self.proc = None

    def tearDown(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate(); self.proc.wait(timeout=8)
        self.temp.cleanup()

    def launch(self, args):
        self.master, self.slave = pty.openpty()
        self.proc = subprocess.Popen([sys.executable, str(ROOT / "src" / "harness_cli" / "chat.py"), *args],
            stdin=self.slave, stdout=self.slave, stderr=self.slave, env=self.env, cwd=self.root, start_new_session=True)
        self.output = b""

    def expect(self, expected):
        until = time.monotonic() + 10
        while expected not in self.output and time.monotonic() < until:
            if select.select([self.master], [], [], .1)[0]:
                self.output += os.read(self.master, 65536)
            if self.proc.poll() is not None:
                break
        self.assertIn(expected, self.output, self.output.decode(errors="replace"))
        self.output = self.output[self.output.index(expected) + len(expected):]

    def finish(self):
        os.write(self.master, b"exit\n")
        # Intentionally leave echoed output unread: terminal restoration must
        # finish even when an outer PTY reader has paused (notably on macOS).
        self.proc.wait(timeout=8)
        self.assertEqual(self.proc.returncode, 0, self.output)
        os.close(self.master); os.close(self.slave)

    def api_profiles(self):
        (self.root / "providers.yaml").write_text(json.dumps({
            "providers": {"example": {"openai_base_url": "https://example.invalid/v1",
                         "anthropic_base_url": "https://example.invalid/anthropic",
                         "env_key": "EXAMPLE_API_KEY", "protocol": "responses"}},
            "profiles": {"native": {"provider": "native"},
                         "deepseek": {"provider": "example", "cli": "codex", "model": "example-model"},
                         "other": {"provider": "example", "cli": "codex", "model": "other-model"}}}))
        self.env["EXAMPLE_API_KEY"] = "test-credential"
        self.env["HARNESS_PROFILE"] = "native"

    def saved_session(self):
        path = next((self.root / "state" / "chat").glob("*/state.json"))
        return path, json.loads(path.read_text())

    def test_api_shortcut_skips_native_login_and_resume_pins_profile(self):
        self.api_profiles()
        self.env["FAKE_DENY_NATIVE_AUTH"] = "1"
        self.launch(["deepseek", "explain this"])
        self.expect(b"FAKE_READY codex")
        self.finish()
        path, state = self.saved_session()
        self.assertEqual(state["profile"], "deepseek")
        self.env["HARNESS_PROFILE"] = "other"
        self.launch(["--resume", path.parent.name])
        self.expect(("FAKE_READY codex " + state["native_session"]).encode())
        self.finish()
        launches = [json.loads(row) for row in (self.root / "launches.jsonl").read_text().splitlines()]
        self.assertEqual([row["profile"] for row in launches], ["deepseek", "deepseek"])
        self.assertTrue(all(row["credential"] for row in launches))
        self.assertNotIn('forced_login_method="chatgpt"', launches[-1]["args"])

    def test_older_checkpoint_resumes_native_despite_global_api_profile(self):
        self.api_profiles()
        self.launch(["codex"])
        self.expect(b"FAKE_READY codex")
        self.finish()
        path, state = self.saved_session()
        state.pop("profile")
        path.write_text(json.dumps(state))
        self.env["HARNESS_PROFILE"] = "deepseek"
        self.launch(["--resume", path.parent.name])
        self.expect(("FAKE_READY codex " + state["native_session"]).encode())
        self.finish()
        self.assertEqual(self.saved_session()[1]["profile"], "native")

    def test_same_cli_provider_switch_creates_segment_with_history(self):
        self.api_profiles()
        self.launch(["deepseek"])
        self.expect(b"FAKE_READY codex")
        os.write(self.master, b"\x1d")
        self.expect(b"Enter to resume:")
        os.write(self.master, b"switch other\n")
        self.expect(b"FAKE_READY codex")
        self.finish()
        _, state = self.saved_session()
        launches = [json.loads(row) for row in (self.root / "launches.jsonl").read_text().splitlines()]
        self.assertEqual([row["profile"] for row in launches], ["deepseek", "other"])
        self.assertNotEqual(launches[0]["id"], launches[1]["id"])
        self.assertEqual(state["profile"], "other")
        self.assertIn("original user request", Path(state["history"][0]).read_text())

    def test_explicit_profile_change_on_resume_creates_new_segment(self):
        self.api_profiles()
        self.launch(["deepseek"])
        self.expect(b"FAKE_READY codex")
        self.finish()
        path, before = self.saved_session()
        self.launch(["--resume", path.parent.name, "--profile", "other"])
        self.expect(b"FAKE_READY codex")
        self.finish()
        _, after = self.saved_session()
        self.assertEqual(after["profile"], "other")
        self.assertNotEqual(before["native_session"], after["native_session"])
        self.assertIn("original user request", Path(after["history"][0]).read_text())

    def test_failed_same_cli_provider_switch_restores_source_profile(self):
        self.api_profiles()
        self.launch(["deepseek"])
        self.expect(b"FAKE_READY codex")
        os.write(self.master, b"\x1d")
        self.expect(b"Enter to resume:")
        os.write(self.master, b"switch other invalid-model\n")
        self.proc.wait(timeout=8)
        self.assertEqual(self.proc.returncode, 2)
        os.close(self.master); os.close(self.slave)
        path, state = self.saved_session()
        self.assertEqual(state["profile"], "deepseek")
        self.assertTrue(state["native_session"])
        self.launch(["--resume", path.parent.name])
        self.expect(("FAKE_READY codex " + state["native_session"]).encode())
        self.finish()

    def test_grok_shortcut_launches_cursor_with_grok_model(self):
        self.api_profiles()
        self.env["HARNESS_PROFILE"] = "deepseek"
        self.launch(["grok", "explain this"])
        self.expect(b"FAKE_READY cursor")
        self.finish()
        launches = [json.loads(row) for row in (self.root / "launches.jsonl").read_text().splitlines()]
        self.assertEqual(len(launches), 1)
        launch = launches[0]
        self.assertEqual(launch["cli"], "cursor")
        self.assertEqual(launch["profile"], "native")
        self.assertEqual(launch["args"][launch["args"].index("--model") + 1], "cursor-grok-4.6-high")
        self.assertEqual(launch["args"][-1], "explain this")
        self.assertNotIn("grok", launch["args"])

    def test_each_cli_can_start_a_fresh_session(self):
        for cli in ("claude", "codex", "cursor", "opencode"):
            with self.subTest(cli=cli):
                self.launch([cli, "chosen-model"])
                self.expect(('FAKE_READY ' + cli).encode())
                self.finish()
                launch = json.loads((self.root / "launches.jsonl").read_text().splitlines()[-1])
                self.assertEqual(launch['cli'], cli)
                self.assertNotIn('--resume', launch['args'])
                self.assertNotIn('--session', launch['args'])
                states = [json.loads(path.read_text()) for path in (self.root / "state" / "chat").glob('*/state.json')]
                self.assertTrue(any(state['backend'] == cli and state['native_session'] == launch['id'] for state in states))

    def test_all_clis_start_without_launching_claude_and_resume_native_session(self):
        for cli in ("claude", "codex", "cursor", "opencode"):
            with self.subTest(cli=cli):
                self.launch([cli, "chosen-model", "--resume", "exact-native-id"])
                self.expect(('FAKE_READY '+cli+' exact-native-id').encode())
                self.finish()
                launch = json.loads((self.root / "launches.jsonl").read_text().splitlines()[-1])
                self.assertEqual(launch['cli'], cli)
                self.assertIn("chosen-model", launch['args'])

    def test_manual_cross_cli_switch_stops_source_and_harness_id_resumes_destination(self):
        self.launch(["claude", "opus"])
        self.expect(b"FAKE_READY claude")
        os.write(self.master, b"\x1d")
        self.expect(b"Enter to resume:")
        self.assertEqual((self.root / "stopped").read_text(), "claude\n")
        os.write(self.master, b"switch cursor grok-available\n")
        self.expect(b"FAKE_READY cursor")
        self.finish()
        directories = list((self.root / "state" / "chat").iterdir())
        self.assertEqual(len(directories), 1)
        state = json.loads((directories[0] / "state.json").read_text())
        self.assertEqual(state['backend'], 'cursor')
        self.assertIn('original user request', Path(state['history'][0]).read_text())
        native_id = state['native_session']
        self.launch(["--resume", directories[0].name])
        self.expect(('FAKE_READY cursor '+native_id).encode())
        self.finish()
        last = json.loads((self.root / "launches.jsonl").read_text().splitlines()[-1])
        self.assertNotIn('--model', last['args'])

    def test_switch_key_is_recognized_in_legacy_and_kitty_encodings(self):
        cases = {
            b"\x1d": "legacy",
            b"\x1b[93;5u": "kitty",            # disambiguate only (Ghostty/kitty/WezTerm under Codex or Claude)
            b"\x1b[93:125;5u": "kitty",        # + report alternate keys
            b"\x1b[93:125;5:1u": "kitty",      # + report event types (press)
            b"\x1b[93;69u": "kitty",           # ctrl + caps lock
            b"typing\x1b[93;5uafter": "kitty",
            b"\x1b[93;5:3u": None,             # release event
            b"\x1b[93;6u": None,               # ctrl+shift
            b"\x1b[93;7u": None,               # ctrl+alt
            b"\x1b[93;1u": None,               # bare ]
            b"\x1b[92;5u": None,               # ctrl+backslash
            b"]": None,
        }
        for data, expected in cases.items():
            with self.subTest(data=data):
                self.assertEqual(chat.switch_requested(data), expected)

    def test_kitty_encoded_switch_key_opens_menu_and_pops_keyboard_flags(self):
        self.launch(["claude", "opus"])
        self.expect(b"FAKE_READY claude")
        os.write(self.master, b"\x1b[93:125;5:1u")
        self.expect(b"\x1b[<u")
        self.expect(b"Enter to resume:")
        self.assertEqual((self.root / "stopped").read_text(), "claude\n")
        os.write(self.master, b"switch cursor grok-available\n")
        self.expect(b"FAKE_READY cursor")
        self.finish()
        state = json.loads(next((self.root / "state" / "chat").glob("*/state.json")).read_text())
        self.assertEqual(state["backend"], "cursor")

    def test_kitty_encoded_switch_key_opens_menu_for_every_cli(self):
        for cli in ("claude", "codex", "cursor", "opencode"):
            with self.subTest(cli=cli):
                self.launch([cli, "chosen-model", "--resume", "native-" + cli])
                self.expect(("FAKE_READY " + cli).encode())
                os.write(self.master, b"\x1b[93;5u")
                self.expect(b"\x1b[<u")
                self.expect(b"Enter to resume:")
                self.assertEqual((self.root / "stopped").read_text().splitlines()[-1], cli)
                os.write(self.master, b"\n")  # Enter resumes the same CLI unchanged
                self.expect(("FAKE_READY " + cli + " native-" + cli).encode())
                self.finish()

    def test_switch_before_first_prompt_starts_destination_fresh(self):
        self.env["FAKE_SKIP_HOOK"] = "1"          # source never reports a session (Codex before turn 1)
        self.launch(["codex", "some-model"])
        self.expect(b"FAKE_READY codex")
        os.write(self.master, b"\x1b[93;5u")
        self.expect(b"No conversation to hand over")
        self.expect(b"Enter to resume:")
        self.assertEqual((self.root / "stopped").read_text(), "codex\n")
        os.write(self.master, b"switch claude\n")
        self.expect(b"FAKE_READY claude")
        self.finish()
        state = json.loads(next((self.root / "state" / "chat").glob("*/state.json")).read_text())
        self.assertEqual(state["backend"], "claude")
        self.assertEqual(state["history"], [])
        self.assertNotIn("previous", state)
        last = json.loads((self.root / "launches.jsonl").read_text().splitlines()[-1])
        self.assertEqual(last["cli"], "claude")
        self.assertNotIn("--resume", last["args"])
        self.assertFalse(any("handoff.md" in a for a in last["args"]))

    def test_switch_provider_shortcut_launches_grok_via_cursor(self):
        self.launch(["claude", "opus", "--resume", "native-claude"])
        self.expect(b"FAKE_READY claude native-claude")
        os.write(self.master, b"\x1d")
        self.expect(b"Enter to resume")
        os.write(self.master, b"switch grok\n")
        self.expect(b"FAKE_READY cursor")
        self.finish()
        last = json.loads((self.root / "launches.jsonl").read_text().splitlines()[-1])
        self.assertEqual(last["cli"], "cursor")
        self.assertEqual(last["args"][last["args"].index("--model") + 1], "cursor-grok-4.6-high")
        state = json.loads(next((self.root / "state" / "chat").glob("*/state.json")).read_text())
        self.assertEqual(state["backend"], "cursor")

    def test_switch_bare_provider_uses_cli_default_model(self):
        self.launch(["claude", "opus", "--resume", "native-claude"])
        self.expect(b"FAKE_READY claude native-claude")
        os.write(self.master, b"\x1d")
        self.expect(b"Enter to resume")
        os.write(self.master, b"switch codex\n")
        self.expect(b"FAKE_READY codex")
        self.finish()
        last = json.loads((self.root / "launches.jsonl").read_text().splitlines()[-1])
        self.assertEqual(last["cli"], "codex")
        self.assertNotIn("--model", last["args"])

    def test_empty_claude_session_switches_fresh_without_failed_transfer(self):
        # Reproduces Ctrl-] in an untouched Claude session: a session id exists but no turns, and it is
        # not resumable. The switch must start the destination fresh, never abort with "no recoverable
        # conversation" and never try to --resume the empty id.
        self.env["FAKE_EMPTY_TRANSCRIPT"] = "1"
        self.launch(["claude", "opus"])
        self.expect(b"FAKE_READY claude")
        os.write(self.master, b"\x1d")
        self.expect(b"No conversation to hand over")
        self.expect(b"Enter to resume")
        del self.env["FAKE_EMPTY_TRANSCRIPT"]
        os.write(self.master, b"switch grok\n")
        self.expect(b"FAKE_READY cursor")
        self.finish()
        last = json.loads((self.root / "launches.jsonl").read_text().splitlines()[-1])
        self.assertEqual(last["cli"], "cursor")
        self.assertEqual(last["args"][last["args"].index("--model") + 1], "cursor-grok-4.6-high")
        self.assertNotIn("--resume", last["args"])
        state = json.loads(next((self.root / "state" / "chat").glob("*/state.json")).read_text())
        self.assertEqual(state["backend"], "cursor")
        self.assertNotIn("previous", state)
        self.assertFalse(any("handoff.md" in a for a in last["args"]))

    def test_switch_from_empty_non_claude_session_starts_fresh(self):
        # Reproduces chaining switches: land in a freshly launched Cursor (session id, no completed turn),
        # then switch again before typing. Must start the destination fresh, not abort with "no readable
        # JSONL transcript yet" and resume the empty source.
        self.env["FAKE_EMPTY_TRANSCRIPT"] = "1"
        self.launch(["cursor", "cursor-grok-4.6-high"])
        self.expect(b"FAKE_READY cursor")
        os.write(self.master, b"\x1d")
        self.expect(b"Enter to resume")
        del self.env["FAKE_EMPTY_TRANSCRIPT"]
        os.write(self.master, b"switch codex\n")
        self.expect(b"no conversation yet")   # printed when the switch finds no turn to hand over
        self.expect(b"FAKE_READY codex")
        self.finish()
        last = json.loads((self.root / "launches.jsonl").read_text().splitlines()[-1])
        self.assertEqual(last["cli"], "codex")
        self.assertNotIn("resume", last["args"])
        state = json.loads(next((self.root / "state" / "chat").glob("*/state.json")).read_text())
        self.assertEqual(state["backend"], "codex")
        self.assertNotIn("previous", state)

    def test_failed_destination_keeps_harness_id_resuming_source(self):
        self.launch(["claude", "opus"])
        self.expect(b"FAKE_READY claude")
        os.write(self.master, b"\x1d")
        self.expect(b"Enter to resume:")
        os.write(self.master, b"switch cursor invalid-model\n")
        self.proc.wait(timeout=8)
        self.assertEqual(self.proc.returncode, 2)
        os.close(self.master); os.close(self.slave)
        directory = next((self.root / "state" / "chat").iterdir())
        state = json.loads((directory / "state.json").read_text())
        self.assertEqual(state['backend'], 'claude')
        self.assertTrue(state['native_session'])
        self.launch(["--resume", directory.name])
        self.expect(('FAKE_READY claude ' + state['native_session']).encode())
        self.finish()

    def test_manual_model_change_resumes_same_native_session(self):
        self.launch(["cursor", "first-model", "--resume", "same-id"])
        self.expect(b"FAKE_READY cursor same-id")
        os.write(self.master, b"\x1d")
        self.expect(b"Enter to resume:")
        os.write(self.master, b"model second-model\n")
        self.expect(b"FAKE_READY cursor same-id")
        self.finish()
        launches = [json.loads(row) for row in (self.root / "launches.jsonl").read_text().splitlines()]
        self.assertEqual([row['id'] for row in launches], ['same-id','same-id'])
        self.assertIn('second-model', launches[-1]['args'])


if __name__ == '__main__':
    unittest.main()
