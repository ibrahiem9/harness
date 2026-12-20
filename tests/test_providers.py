"""Provider selection and credentials are shared by chats and direct runs."""
import json
import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import tomlkit
import yaml

from harness_cli import core


class ProviderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = self.root / 'config'
        self.config.mkdir()
        for name, value in {'HARNESS': self.config, 'BUILD': self.root / 'build',
                            'STATE': self.root / 'state', 'SECRETS': self.config / 'secrets.env'}.items():
            context = patch.object(core, name, value)
            context.start()
            self.addCleanup(context.stop)
        context = patch.dict(os.environ, {}, clear=True)
        context.start()
        self.addCleanup(context.stop)
        context = patch.object(core, 'executable', side_effect=lambda cli, config: '/fake/' + cli)
        context.start()
        self.addCleanup(context.stop)

    def secrets(self, text):
        core.SECRETS.write_text(text)
        core.SECRETS.chmod(0o600)

    def test_shortcut_and_legacy_explicit_routing(self):
        providers = core.cfg()[1]
        self.assertEqual(core.profile_cli('deepseek', providers), 'codex')
        with self.assertRaisesRegex(ValueError, 'has no CLI'):
            core.profile_cli('glm', providers)
        self.secrets('ZHIPU_API_KEY=key\n')
        command, _ = core.launch_args('claude', [], profile='glm')
        self.assertIn('glm-5', command)

    def test_reserved_shortcuts_and_invalid_cli_are_rejected(self):
        for profile in ('codex', 'claude', 'cursor', 'opencode', 'grok'):
            (self.config / 'config.yaml').write_text(yaml.safe_dump({'profiles': {profile: {'provider': 'native'}}}))
            with self.subTest(profile=profile), self.assertRaisesRegex(ValueError, 'reserved'):
                core.cfg()
        (self.config / 'config.yaml').write_text('profiles:\n  worker: {provider: native, cli: other}\n')
        with self.assertRaisesRegex(ValueError, 'profiles.worker.cli'):
            core.cfg()
        (self.config / 'config.yaml').write_text('profiles:\n  native: {provider: deepseek, model: deepseek-flash}\n')
        with self.assertRaisesRegex(ValueError, 'profiles.native must use provider: native'):
            core.cfg()

    def test_deepseek_codex_catalog_and_api_credentials(self):
        self.secrets('DEEPSEEK_API_KEY=secret-value\nUNRELATED_SECRET=never-forward\n')
        command, env = core.launch_args('codex', [], profile='deepseek')
        self.assertEqual(env['HARNESS_PROFILE'], 'deepseek')
        self.assertEqual(env['DEEPSEEK_API_KEY'], 'secret-value')
        self.assertNotIn('UNRELATED_SECRET', env)
        self.assertNotIn('secret-value', ' '.join(command))
        self.assertIn('model_providers.harness_deepseek.requires_openai_auth=false', command)
        self.assertNotIn('forced_login_method="chatgpt"', command)
        self.assertIn('features.code_mode.enabled=false', command)
        catalog = json.loads((core.BUILD / 'codex/deepseek.models.json').read_text())
        self.assertEqual(catalog['models'][0]['slug'], 'deepseek-flash')
        self.assertTrue(catalog['models'][0]['base_instructions'])

    def test_native_isolates_inherited_provider_without_forcing_model(self):
        os.environ.update(HARNESS_PROFILE='deepseek', HARNESS_PROVIDER='deepseek', ANTHROPIC_AUTH_TOKEN='wrong', OPENAI_BASE_URL='wrong', CODEX_API_KEY='wrong', CLAUDE_CODE_SUBAGENT_MODEL='wrong', OPENCODE_CONFIG_CONTENT='{"provider": "wrong"}')
        command, env = core.launch_args('codex', ['resume', 'id'], profile='native')
        self.assertEqual(command, ['/fake/codex', 'resume', 'id'])
        self.assertEqual(env['HARNESS_PROFILE'], 'native')
        self.assertFalse(any(key.startswith(('ANTHROPIC_', 'OPENAI_', 'CODEX_API_')) for key in env))
        self.assertNotIn('CLAUDE_CODE_SUBAGENT_MODEL', env)
        self.assertNotIn('OPENCODE_CONFIG_CONTENT', env)
        self.assertFalse(core.BUILD.exists())

    def test_environment_wins_and_secrets_are_data(self):
        self.secrets('export DEEPSEEK_API_KEY="$(touch never)"\n')
        self.assertEqual(core.load_secrets()['DEEPSEEK_API_KEY'], '$(touch never)')
        os.environ['DEEPSEEK_API_KEY'] = 'environment-wins'
        self.assertEqual(core.load_secrets()['DEEPSEEK_API_KEY'], 'environment-wins')
        _, env = core.launch_args('claude', [], profile='deepseek')
        self.assertEqual(env['ANTHROPIC_AUTH_TOKEN'], 'environment-wins')
        core.SECRETS.chmod(0o644)
        with self.assertRaisesRegex(ValueError, 'mode 600'):
            core.load_secrets()
        self.secrets('NOT AN ASSIGNMENT\n')
        with self.assertRaisesRegex(ValueError, 'expected NAME=value'):
            core.load_secrets()

    def test_bridge_needs_only_bridge_credential(self):
        self.secrets('LITELLM_MASTER_KEY=bridge-only\n')
        command, env = core.launch_args('codex', [], profile='glm')
        self.assertEqual(env['LITELLM_MASTER_KEY'], 'bridge-only')
        self.assertNotIn('ZHIPU_API_KEY', env)
        self.assertIn('model_providers.harness_zhipu.env_key="LITELLM_MASTER_KEY"', command)

    def test_explicit_model_wins_for_each_provider_runtime(self):
        self.secrets('DEEPSEEK_API_KEY=key\n')
        for cli in ('codex', 'claude', 'opencode'):
            with self.subTest(cli=cli):
                command, _ = core.launch_args(cli, ['--model', 'chosen'], profile='deepseek')
                self.assertEqual(command.count('--model'), 1)
                self.assertNotIn('model="deepseek-flash"', command)

    def test_codex_endpoint_reasoning_and_config_overrides(self):
        profile = core.resolve_profile(core.cfg()[1], 'deepseek', {})
        profile.update(codex_base_url='https://example.test/responses', reasoning='max', codex={'features': {'custom': True}})
        doc = tomlkit.parse(core.render_codex_profile(profile, core.cfg()[0]))
        self.assertEqual(doc['model_providers']['harness_deepseek']['base_url'], 'https://example.test/responses')
        self.assertEqual(doc['model_reasoning_effort'], 'max')
        self.assertFalse(doc['features']['code_mode']['enabled'])
        self.assertTrue(doc['features']['custom'])

    def test_delegation_and_local_instructions(self):
        h, providers, _, env = core.cfg()
        h.update(delegation={'profiles': ['deepseek']}, instructions='Keep this local instruction.')
        text = core.render_agents_md(h, env, providers)
        self.assertIn('`deepseek`: deepseek-flash', text)
        self.assertIn('Keep this local instruction.', text)

    def test_mcp_scope_uses_requested_workspace(self):
        workspace = self.root / 'workspace'
        workspace.mkdir()
        (self.config / 'mcp.yaml').write_text(yaml.safe_dump({'servers': {'local': {'scope': 'local', 'cwd': str(workspace), 'type': 'stdio', 'command': 'server'}}}))
        inside, _ = core.launch_args('codex', [], profile='native', cwd=workspace)
        outside, _ = core.launch_args('codex', [], profile='native', cwd=self.root)
        self.assertTrue(any('mcp_servers.local=' in arg for arg in inside))
        self.assertFalse(any('mcp_servers.local=' in arg for arg in outside))

    def test_select_profile_before_credentials_or_build(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(core.use('deepseek'), 0)
        self.assertIn('before launch', output.getvalue())
        self.assertEqual(core.active_profile(), 'deepseek')
        self.assertFalse(core.BUILD.exists())

    def test_target_doctor_checks_only_selected_managed_entries(self):
        from harness_cli.managed import Installation
        with contextlib.redirect_stdout(io.StringIO()):
            transaction = Installation(core.STATE)
            transaction.merge(self.root / 'codex.json', {'owned': True}, 'json', 'codex')
            transaction.file(self.root / 'claude.txt', 'claude instructions', 'claude')
            self.assertEqual(transaction.commit(), 0)
        (self.root / 'claude.txt').write_text('unrelated drift')
        with patch.object(core, 'build', return_value=0), patch('harness_cli.ownership.load_manifest', return_value={'targets': {}}), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(core.doctor(target='codex'), 0)
            self.assertEqual(core.doctor(target='claude'), 1)
            (self.root / 'codex.json').write_text('{"owned": false, "user": true}')
            self.assertEqual(core.doctor(target='codex'), 1)

    def test_build_and_install_render_do_not_persist_secrets(self):
        from harness_cli.installation import render
        (self.config / 'mcp.yaml').write_text(yaml.safe_dump({'servers': {'private': {'type': 'stdio', 'command': 'server', 'env': {'SERVER_TOKEN': '${PRIVATE_TOKEN}'}}}}))
        self.secrets('PRIVATE_TOKEN=must-never-persist\nDEEPSEEK_API_KEY=provider-secret\n')
        with patch.object(core, 'load_secrets', side_effect=AssertionError('render must not read secrets')):
            files = render()
        rendered = '\n'.join(files.values())
        self.assertNotIn('must-never-persist', rendered)
        self.assertNotIn('provider-secret', rendered)
        self.assertIn('${PRIVATE_TOKEN}', rendered)
        self.assertIn('${env:PRIVATE_TOKEN}', rendered)
        spec = core.mcp_for(core.cfg()[2], 'user', {'PRIVATE_TOKEN': 'must-never-persist'}, 'codex')['private']
        self.assertEqual(spec['env_vars'], ['SERVER_TOKEN'])
        self.assertNotIn('env', spec)
        for cli in ('codex', 'claude', 'cursor', 'opencode'):
            with self.subTest(cli=cli):
                command, env = core.launch_args(cli, [], profile='native')
                self.assertEqual(env['SERVER_TOKEN' if cli == 'codex' else 'PRIVATE_TOKEN'], 'must-never-persist')
                self.assertNotIn('must-never-persist', ' '.join(command))

    def test_native_without_mcp_does_not_read_unrelated_credentials(self):
        self.secrets('MALFORMED SECRET\n')
        core.SECRETS.chmod(0o644)
        command, env = core.launch_args('codex', [], profile='native')
        self.assertEqual(command, ['/fake/codex'])
        self.assertEqual(env['HARNESS_PROFILE'], 'native')
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(core.use('native'), 0)

    def test_hooks_can_be_disabled_and_sync_is_opt_in(self):
        h, providers, mcp, _ = core.cfg()
        _, plugin, _ = core.render_opencode(h, providers, mcp, {})
        self.assertNotIn('session-start/memsync.sh', plugin)
        h['hooks']['enabled'] = []
        self.assertEqual(core.hook_groups(h, True), {})
        self.assertEqual(core.cursor_hooks(h)['hooks'], {})
        _, plugin, _ = core.render_opencode(h, providers, mcp, {})
        self.assertIn('const SESSION_START = []', plugin)

    def test_invalid_mcp_environment_is_rejected_before_launch(self):
        for env in ({'TOKEN': 123}, {'BAD NAME': 'x'}):
            (self.config / 'mcp.yaml').write_text(yaml.safe_dump({'servers': {'bad': {'command': 'server', 'type': 'stdio', 'env': env}}}))
            with self.subTest(env=env), self.assertRaisesRegex(ValueError, 'env must map'):
                core.cfg()

    def test_mcp_cannot_override_native_provider_auth(self):
        (self.config / 'mcp.yaml').write_text(yaml.safe_dump({'servers': {'auth': {'type': 'stdio', 'command': 'server', 'env': {'ANTHROPIC_AUTH_TOKEN': '${TOKEN}'}}}}))
        self.secrets('TOKEN=mcp-value\n')
        with self.assertRaisesRegex(ValueError, 'conflicts with the selected provider'):
            core.launch_args('codex', [], profile='native')

    def test_invalid_secret_value_fails_before_execution(self):
        self.secrets('DEEPSEEK_API_KEY=bad\x00value\n')
        with self.assertRaisesRegex(ValueError, 'cannot contain a NUL byte'):
            core.launch_args('codex', [], profile='deepseek')
