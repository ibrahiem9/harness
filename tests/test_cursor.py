"""Cursor config preservation, scope boundaries, and native hook context."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
from harness_cli import core as harness, memory
from harness_cli.paths import RESOURCES


class CursorTests(unittest.TestCase):
    def test_scoped_plugins_include_children_not_siblings(self):
        mcp = {"servers": {"global": {}, "local": {"scope": "local", "cwd": "/work/team"}}}
        self.assertEqual(harness.cursor_plugins(mcp, ["/work/team/repo"]), [str(harness.BUILD / "cursor/plugins/local")])
        self.assertEqual(harness.cursor_plugins(mcp, ["/work/team-other"]), [])
        self.assertEqual(harness.cursor_plugins(mcp, []), [])

    def test_merge_preserves_custom_hooks_and_removes_obsolete_owned_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "hooks.json"
            old = {"version": 1, "hooks": {"sessionStart": [{"command": "echo custom"}],
                   "preToolUse": [{"command": f"bash {harness.HARNESS}/hooks/old.sh"}]}}
            path.write_text(json.dumps(old))
            desired = harness.cursor_hooks({"hooks": {}})
            harness.merge_cursor_file(path, desired, True)
            self.assertEqual(json.loads(path.read_text()), old)
            with patch.object(harness, "BACKUPS", Path(tmp) / "backups"):
                harness.merge_cursor_file(path, desired, False)
                first = path.read_bytes()
                harness.merge_cursor_file(path, desired, False)
            self.assertEqual(path.read_bytes(), first)
            merged = json.loads(first)
            self.assertIn({"command": "echo custom"}, merged["hooks"]["sessionStart"])
            self.assertEqual(merged["hooks"]["preToolUse"], [])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_global_mcp_scope_change_preserves_unowned_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "mcp.yaml").write_text('servers:\n  local: {scope: local, cwd: /work/team}\n')
            path = base / "mcp.json"
            path.write_text(json.dumps({"mcpServers": {"local": {"url": "https://local.invalid"}, "personal": {"url": "https://personal.invalid"}}}))
            with patch.object(harness, "HARNESS", base), patch.object(harness, "BACKUPS", base / "backups"):
                harness.merge_cursor_file(path, {"mcpServers": {}}, False)
            self.assertEqual(set(json.loads(path.read_text())["mcpServers"]), {"personal"})

    @unittest.skipUnless(shutil.which("bun"), "OpenCode plugin runtime unavailable")
    def test_opencode_session_hook_records_only_main_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            config = {"hooks": {"timeout": 5, "context_budget": True}}
            with patch.object(harness, "HARNESS", ROOT):
                _, plugin, _ = harness.render_opencode(config, {"profiles": {}}, {"servers": {}}, {})
            path = base / "plugin.ts"
            path.write_text(plugin)
            script = """import { HarnessHooks } from './plugin.ts';
const hooks = await HarnessHooks({directory: process.cwd(), client: {}, $: null});
await hooks.event({event: {type: 'session.created', properties: {info: {id: 'main-session', directory: process.cwd()}}}});
await hooks.event({event: {type: 'session.created', properties: {info: {id: 'child-session', parentID: 'main-session', directory: process.cwd()}}}});
"""
            (base / "check.ts").write_text(script)
            env = {**os.environ, "HARNESS_HOME": str(ROOT), "HARNESS_CHAT_CLI": "opencode", "HARNESS_CHAT_RUN": str(base), "PYTHONPATH": str(ROOT / "src")}
            subprocess.run(["bun", "run", "check.ts"], cwd=base, env=env, capture_output=True, text=True, check=True)
            self.assertEqual(json.loads((base / "native.json").read_text())["session_id"], "main-session")

    def test_session_hook_uses_workspace_not_user_hook_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            shutil.copytree(RESOURCES / "hooks", base / "hooks")
            (base / "bin").mkdir()
            (base / "bin/memsync").write_text('#!/bin/sh\nexit 0\n')
            (base / "bin/memsync").chmod(0o700)
            (base / "build").mkdir()
            (base / "build/AGENTS.md").write_text('HARNESS_CONTEXT_MARKER')
            workspace = base / "project"
            workspace.mkdir()
            with patch.object(memory, "DATA", base / "data"):
                mem = memory.project_path(workspace)
            mem.mkdir(parents=True)
            (mem / "MEMORY.md").write_text('PROJECT_MEMORY_MARKER')
            env = {**os.environ, "HARNESS_HOME": str(base), "HARNESS_DATA_DIR": str(base / "data"),
                   "HARNESS_BUILD_DIR": str(base / "build"), "HARNESS_STATE_DIR": str(base / "state"),
                   "HARNESS_RESOURCE_DIR": str(base), "HARNESS_PYTHON": sys.executable,
                   "PYTHONPATH": str(ROOT / "src")}
            env.pop("HARNESS_CHAT_RUN", None)
            result = subprocess.run(['bash', str(base / 'hooks/cursor-session-start.sh')],
                                    input=json.dumps({'workspace_roots': [str(workspace)]}),
                                    capture_output=True, text=True, cwd=base, env=env, check=True)
            context = json.loads(result.stdout)['additional_context']
            self.assertIn('HARNESS_CONTEXT_MARKER', context)
            self.assertIn('PROJECT_MEMORY_MARKER', context)


class CoreSafetyTests(unittest.TestCase):
    def test_empty_config_build_check_and_dry_install_do_not_write(self):
        from contextlib import ExitStack
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            for key, value in {"HARNESS": root / "config", "STATE": root / "state", "BUILD": root / "build", "CODEX": root / "codex", "AGENTS_DIR": root / "agents", "SECRETS": root / "secrets"}.items():
                stack.enter_context(patch.object(harness, key, value))
            stack.enter_context(patch("harness_cli.installation.STATE", root / "state"))
            stack.enter_context(patch("harness_cli.installation.CONFIG", root / "config"))
            self.assertEqual(harness.build(check=True), 1)
            harness.install_codex_skills(dry=True)
            self.assertEqual(list(root.iterdir()), [])
            self.assertEqual(harness.build(check=False), 0)
            self.assertEqual(harness.build(check=True), 0)

    def test_claude_settings_merge_preserves_permissions_and_custom_hooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / "settings.json"
            old = {"permissions": {"allow": ["Bash(custom)"]}, "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo custom"}]}]}, "statusLine": {"command": "echo personal"}}
            settings.write_text(json.dumps(old))
            with patch.object(harness, "CLAUDE", root), patch.object(harness, "BACKUPS", root / "backups"):
                harness.merge_claude_settings({"hooks": {"context_budget": True}}, {}, False)
            actual = json.loads(settings.read_text())
            self.assertEqual(actual["permissions"], old["permissions"])
            self.assertEqual(actual["statusLine"], old["statusLine"])
            self.assertIn(old["hooks"]["SessionStart"][0], actual["hooks"]["SessionStart"])

    def test_codex_merge_preserves_other_mcp_and_dry_run(self):
        import tomlkit
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "config.toml"
            original = '[mcp_servers.personal]\nurl = "https://personal.invalid"\n'
            path.write_text(original)
            config = {"codex": {"project_doc_max_bytes": 32768, "project_doc_fallback_filenames": []}}
            mcp = {"servers": {"shared": {"type": "http", "url": "https://shared.invalid"}}}
            with patch.object(harness, "CODEX", root), patch.object(harness, "BACKUPS", root / "backups"):
                harness.merge_codex_config(config, mcp, {}, True)
                self.assertEqual(path.read_text(), original)
                harness.merge_codex_config(config, mcp, {}, False)
            self.assertEqual(set(tomlkit.parse(path.read_text())["mcp_servers"]), {"personal", "shared"})

    def test_launch_codex_uses_configured_binary_and_inline_responses_overlay(self):
        from harness_cli.adapters import validate_profile
        profile = {"provider": "example", "model": "model-x", "openai_base_url": "https://example.invalid/v1", "env_key": "EXAMPLE_KEY", "protocol": "responses"}
        config = {"codex": {"reasoning": "high"}, "binaries": {"codex": "/unused"}}
        providers = {"providers": {"example": profile}, "profiles": {"test": profile}}
        with patch.object(harness, "cfg", return_value=(config, providers, {"servers": {}}, {})), patch.object(harness, "active_profile", return_value="test"), patch.object(harness, "load_secrets", return_value={"EXAMPLE_KEY": "test-secret"}), patch.object(harness, "executable", return_value="/fake/codex"):
            command, env = harness.launch_args("codex", ["hello"])
        self.assertEqual(command[0], "/fake/codex")
        self.assertIn('model="model-x"', command)
        self.assertTrue(any(value.startswith("model_providers.harness_example.") for value in command))
        self.assertNotIn("test-secret", " ".join(command))
        self.assertEqual(env["EXAMPLE_KEY"], "test-secret")
        with self.assertRaises(ValueError):
            validate_profile("codex", {**profile, "protocol": "chat-completions"})
        with self.assertRaises(ValueError):
            validate_profile("cursor", profile)
        with self.assertRaises(ValueError):
            validate_profile("opencode", profile)
        validate_profile("opencode", {**profile, "protocol": "chat-completions"})


class ReleaseRegressionTests(unittest.TestCase):
    def test_codex_merge_replaces_link_without_mutating_shared_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            shared = base / "shared.toml"
            shared.write_text('model="original"\n')
            codex = base / "codex"
            codex.mkdir()
            config = codex / "config.toml"
            config.symlink_to(shared)
            settings = {"codex": {"project_doc_max_bytes": 32768, "project_doc_fallback_filenames": []}}
            with patch.object(harness, "CODEX", codex), patch.object(harness, "BACKUPS", base / "backups"):
                harness.merge_codex_config(settings, {"servers": {}}, {}, False)
            self.assertEqual(shared.read_text(), 'model="original"\n')
            self.assertFalse(config.is_symlink())
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)

    def test_all_profile_ids_validated_before_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "providers.yaml").write_text('profiles:\n  "../escape": {provider: native}\n')
            with patch.object(harness, "HARNESS", base), self.assertRaisesRegex(ValueError, "invalid profiles name"):
                harness.cfg()

    def test_native_run_drops_stale_routed_credentials(self):
        settings = {"claude": {}, "codex": {}}
        providers = {"profiles": {"native": {"provider": "native"}}}
        with patch.object(harness, "cfg", return_value=(settings, providers, {"servers": {}}, {})), patch.object(harness, "active_profile", return_value="native"), patch.object(harness, "load_secrets", return_value={"ANTHROPIC_AUTH_TOKEN": "secret-from-file"}), patch.object(harness, "executable", return_value="/fake/claude"), patch.dict(os.environ, {"ANTHROPIC_BASE_URL": "https://old.invalid", "OPENAI_API_KEY": "stale-secret"}):
            _, env = harness.launch_args("claude", [])
        self.assertNotIn("ANTHROPIC_AUTH_TOKEN", env)
        self.assertNotIn("ANTHROPIC_BASE_URL", env)
        self.assertNotIn("OPENAI_API_KEY", env)

    def test_local_mcp_secret_values_stay_out_of_argv(self):
        mcp = {"servers": {"scoped.test": {"type": "stdio", "scope": "local", "cwd": "/work", "command": "server", "env": {"SERVER_TOKEN": "${PRIVATE_TOKEN}", "MODE": "safe"}}}}
        args = harness.codex_local_mcp_args(mcp, {"PRIVATE_TOKEN": "sensitive-value"}, Path("/work/repo"))
        self.assertNotIn("sensitive-value", " ".join(args))
        self.assertIn('mcp_servers."scoped.test"=', args[1])
        self.assertIn('env_vars = ["SERVER_TOKEN"]', args[1])
        self.assertEqual(harness.codex_local_mcp_environment(mcp, {"PRIVATE_TOKEN": "sensitive-value"}, Path("/work/repo")), {"SERVER_TOKEN": "sensitive-value"})
        self.assertEqual(harness.codex_local_mcp_environment(mcp, {}, Path("/elsewhere")), {})

    def test_opencode_runtime_mcp_resolves_secret_and_filters_scopes(self):
        mcp = {"servers": {
            "global": {"type": "stdio", "command": "server", "env": {"TOKEN": "${PRIVATE_TOKEN}"}},
            "local": {"type": "stdio", "command": "local-server", "scope": "local", "cwd": "/work"},
            "elsewhere": {"type": "stdio", "command": "other-server", "scope": "local", "cwd": "/other"},
        }}
        rendered = harness.opencode_runtime_mcp(mcp, {"PRIVATE_TOKEN": "private-value"}, Path("/work/repo"))
        self.assertEqual(set(rendered), {"global", "local"})
        self.assertEqual(rendered["global"]["environment"], {"TOKEN": "private-value"})


class DoctorOwnershipTests(unittest.TestCase):
    def test_removed_owned_key_is_drift_even_when_back_to_original(self):
        before = {"personal": True}
        after = {"personal": True, "mcp": {"shared": {"url": "https://example.invalid"}}}
        self.assertFalse(harness.owned_changes_present(before, after, before))
        self.assertFalse(harness.owned_changes_present(before, after, {"personal": True, "mcp": {}}))
        self.assertTrue(harness.owned_changes_present(before, after, {**after, "personal": False, "extra": "user"}))

    def test_lists_require_added_entries_and_absence_of_removed_entries(self):
        before = {"hooks": ["old", "personal"]}
        after = {"hooks": ["new", "personal"]}
        self.assertTrue(harness.owned_changes_present(before, after, {"hooks": ["new", "extra"]}))
        self.assertFalse(harness.owned_changes_present(before, after, {"hooks": ["personal"]}))
        self.assertFalse(harness.owned_changes_present(before, after, {"hooks": ["new", "old"]}))
        self.assertFalse(harness.owned_changes_present(before, after, {}))

    def test_deleted_owned_key_must_remain_deleted(self):
        self.assertTrue(harness.owned_changes_present({"old": True}, {}, {"personal": True}))
        self.assertFalse(harness.owned_changes_present({"old": True}, {}, {"old": True}))

    def test_schema_version_missing_is_legacy_and_future_is_actionable(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            path = base / "harness.yaml"
            with patch.object(harness, "HARNESS", base):
                harness.cfg()
                path.write_text("schema_version: 1\n")
                harness.cfg()
                for version in ("2", "true", "'1'"):
                    path.write_text(f"schema_version: {version}\n")
                    with self.assertRaisesRegex(ValueError, "supports schema_version: 1"):
                        harness.cfg()


if __name__ == '__main__':
    unittest.main()
