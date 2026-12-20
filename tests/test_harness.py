# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6,<7", "tomlkit>=0.12,<1"]
# ///
"""Behavior tests run only against disposable homes and fake CLIs."""
import hashlib
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

import tomlkit
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]


class HarnessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='harness test ')
        self.base = pathlib.Path(self.tmp.name).resolve()
        self.user = self.base / 'user'
        self.data = self.user / '.local/share/harness'
        self.state = self.user / '.local/state/harness'
        self.build = self.user / '.cache/harness'
        self.codex = self.user / '.codex'
        self.env = dict(os.environ)
        for name in list(self.env):
            if not name.startswith(('HARNESS_', 'XDG_', 'CODEX_', 'CLAUDE_', 'CURSOR_', 'DEEPSEEK_')):
                continue
            self.env.pop(name, None)
        self.env.update(HOME=str(self.user), HARNESS_USER_HOME=str(self.user), PYTHONDONTWRITEBYTECODE='1', UV_OFFLINE='1', PATH=os.pathsep.join([str(ROOT / 'bin'), str(pathlib.Path(sys.executable).parent), self.env['PATH']]))

    def tearDown(self):
        self.tmp.cleanup()

    def run_h(self, *args, ok=True, env=None, root=ROOT):
        result = subprocess.run([sys.executable, str(root / 'bin/harness'), *args], env=env or self.env, capture_output=True, text=True)
        if ok: self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def put(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text)

    def config(self, value):
        self.put(self.user / '.config/harness/config.yaml', yaml.safe_dump(value))

    def tree(self):
        return {str(p.relative_to(self.user)): ('link', os.readlink(p)) if p.is_symlink() else ('file', p.read_bytes(), p.stat().st_mtime_ns) if p.is_file() else ('dir',) for p in self.user.rglob('*')} if self.user.exists() else {}

    def test_clean_dry_run_and_repeated_install(self):
        self.run_h('install', 'codex', '--dry-run')
        self.assertFalse(self.user.exists())
        self.run_h('install', 'codex')
        before = self.tree()
        self.run_h('install', 'codex')
        self.assertEqual(before, self.tree())
        self.assertEqual(self.run_h('use').stdout.strip(), 'native')
        self.assertEqual(sorted(p.name for p in (self.user / '.agents/skills').iterdir()), ['lessons', 'planning', 'testing'])
        self.assertFalse((self.data / 'memory').exists())
        self.assertFalse((self.data / 'lessons').exists())
        before = self.tree()
        self.run_h('rollback', '--dry-run')
        self.assertEqual(before, self.tree())
        self.run_h('rollback')
        self.assertFalse((self.codex / 'config.toml').exists())
        self.assertFalse((self.user / '.zshrc').exists())
        self.assertFalse((self.user / '.local/bin/harness').exists())
        self.run_h('rollback')

    def test_preserves_hooks_mcp_auth_and_exact_rollback(self):
        config = '# User comment\nmodel = "native-model"\nmodel_reasoning_effort = "medium"\n[mcp_servers.october]\ncommand = "node"\n[projects."/my/repo"]\ntrust_level = "trusted"\n[hooks.state.owned]\ntrusted = true\n'
        hooks = {'hooks': {'SessionStart': [{'hooks': [{'type': 'command', 'command': 'october hook'}]}, {'hooks': [{'type': 'command', 'command': 'superset hook'}]}], 'Stop': [{'hooks': [{'type': 'command', 'command': 'notify'}]}]}}
        hooks_text = json.dumps(hooks)
        self.put(self.codex / 'config.toml', config)
        self.put(self.codex / 'hooks.json', hooks_text)
        self.put(self.codex / 'auth.json', '{"private":"do not touch"}')
        self.put(self.codex / 'AGENTS.md', 'User instructions without final newline')
        self.put(self.user / '.zshrc', '# startup\n')
        self.config({'mcp': {'servers': {'local': {'type': 'stdio', 'command': 'my-tool'}, 'project': {'type': 'stdio', 'command': 'project-tool', 'scope': 'project'}}}})
        before = {p: p.read_bytes() for p in [self.codex / x for x in ['config.toml', 'hooks.json', 'auth.json', 'AGENTS.md']] + [self.user / '.zshrc']}
        self.run_h('install', 'codex')
        doc = tomlkit.parse((self.codex / 'config.toml').read_text())
        self.assertEqual(doc['model'], 'native-model')
        self.assertEqual(doc['mcp_servers']['october']['command'], 'node')
        self.assertIn('local', doc['mcp_servers']); self.assertNotIn('project', doc['mcp_servers'])
        after = json.loads((self.codex / 'hooks.json').read_text())
        self.assertEqual(after['hooks']['SessionStart'][:2], hooks['hooks']['SessionStart'])
        self.assertEqual(after['hooks']['Stop'], hooks['hooks']['Stop'])
        self.run_h('rollback')
        for p, contents in before.items(): self.assertEqual(p.read_bytes(), contents, p)

    def test_conflicts_preserve_user_entries(self):
        owned = self.user / '.agents/skills/planning'
        self.put(owned / 'SKILL.md', 'user skill')
        self.put(self.codex / 'harness_deepseek.config.toml', 'model="user-model"\n')
        result = self.run_h('install', 'codex', ok=False)
        self.assertEqual(result.returncode, 1); self.assertIn('CONFLICT', result.stdout)
        self.assertEqual((owned / 'SKILL.md').read_text(), 'user skill')
        self.assertEqual(tomlkit.parse((self.codex / 'harness_deepseek.config.toml').read_text())['model'], 'user-model')
        self.run_h('rollback')
        self.assertEqual((owned / 'SKILL.md').read_text(), 'user skill')

    def test_list_overlay_prunes_only_owned_skills_and_hooks(self):
        self.run_h('install', 'codex')
        self.config({'skills': {'enabled': ['testing', 'tdd']}, 'hooks': {'enabled': []}, 'instructions': 'Local preference.'})
        self.run_h('install', 'codex')
        self.assertFalse((self.user / '.agents/skills/planning').exists())
        self.assertTrue((self.user / '.agents/skills/tdd').is_symlink())
        self.assertEqual(json.loads((self.codex / 'hooks.json').read_text())['hooks']['SessionStart'], [])
        self.assertIn('Local preference.', (self.codex / 'AGENTS.md').read_text())

    def test_rollback_preserves_later_edits(self):
        self.put(self.codex / 'config.toml', 'model="user-model"\n')
        self.run_h('install', 'codex')
        doc = tomlkit.parse((self.codex / 'config.toml').read_text())
        doc['model'] = 'later-model'; doc['mcp_servers'] = {'later': {'command': 'added'}}
        (self.codex / 'config.toml').write_text(tomlkit.dumps(doc))
        hooks = json.loads((self.codex / 'hooks.json').read_text())
        hooks['hooks']['SessionStart'].append({'hooks': [{'type': 'command', 'command': 'later hook'}]})
        (self.codex / 'hooks.json').write_text(json.dumps(hooks))
        with (self.user / '.zshrc').open('a') as f: f.write('# later addition\n')
        self.run_h('rollback')
        doc = tomlkit.parse((self.codex / 'config.toml').read_text())
        self.assertEqual(doc['model'], 'later-model'); self.assertIn('later', doc['mcp_servers']); self.assertNotIn('profiles', doc)
        self.assertEqual(json.loads((self.codex / 'hooks.json').read_text())['hooks']['SessionStart'], [{'hooks': [{'type': 'command', 'command': 'later hook'}]}])
        self.assertEqual((self.user / '.zshrc').read_text(), '# later addition\n')

    def test_credentials_and_no_secret_rendering(self):
        self.env['DEEPSEEK_API_KEY'] = 'test-env-sentinel'
        secrets = self.user / '.config/harness/secrets.env'
        self.put(secrets, 'DEEPSEEK_API_KEY=test-file-sentinel\n'); secrets.chmod(0o600)
        self.run_h('install', 'codex')
        for p in (p for root in (self.data, self.state, self.build) for p in root.rglob('*')):
            if p.is_file():
                self.assertNotIn('test-env-sentinel', p.read_text()); self.assertNotIn('test-file-sentinel', p.read_text())
        secrets.chmod(0o644)
        self.run_h('use', 'deepseek')
        result = self.run_h('launch', 'codex', '--', '--version', ok=False)
        self.assertNotEqual(result.returncode, 0); self.assertIn('mode 600', result.stderr)
        self.run_h('use', 'native')
        self.fake_cli(body='import sys\nsys.exit(0)\n')
        self.run_h('launch', 'codex', '--', '--version')
        self.assertNotEqual(self.run_h('use', 'invalid', ok=False).returncode, 0)

    def test_reinstall_does_not_restore_removed_integrations_on_rollback(self):
        self.put(self.codex / 'config.toml', 'model="native"\n[mcp_servers.october]\ncommand="old-app"\n')
        self.put(self.codex / 'hooks.json', '{"hooks":{"SessionStart":[{"hooks":[{"type":"command","command":"october"}]}]}}')
        self.run_h('install', 'codex')
        doc = tomlkit.parse((self.codex / 'config.toml').read_text())
        del doc['mcp_servers']['october']
        doc['model'] = 'new-native-choice'
        (self.codex / 'config.toml').write_text(tomlkit.dumps(doc))
        hooks = json.loads((self.codex / 'hooks.json').read_text())
        hooks['hooks']['SessionStart'].pop(0)
        (self.codex / 'hooks.json').write_text(json.dumps(hooks))
        self.run_h('install', 'codex')
        self.run_h('rollback')
        doc = tomlkit.parse((self.codex / 'config.toml').read_text())
        self.assertEqual(doc['model'], 'new-native-choice')
        self.assertNotIn('october', doc.get('mcp_servers', {}))
        self.assertNotIn('october', (self.codex / 'hooks.json').read_text())

    def test_independent_project_memory_and_symlink_identity(self):
        roots = [self.base / 'one/project', self.base / 'two/project']
        for p in roots:
            p.mkdir(parents=True); subprocess.run(['git', 'init', '-q', str(p)], check=True)
        (roots[0] / 'nested').mkdir()
        paths = [self.run_h('memory-path', '--cwd', str(p)).stdout.strip() for p in roots]
        self.assertNotEqual(*paths)
        self.assertEqual(self.run_h('memory-path', '--cwd', str(roots[0] / 'nested')).stdout.strip(), paths[0])
        alias = self.base / 'alias'; alias.symlink_to(roots[0])
        self.assertEqual(self.run_h('memory-path', '--cwd', str(alias)).stdout.strip(), paths[0])
        self.put(pathlib.Path(paths[0]) / 'MEMORY.md', 'project one fact')
        result = subprocess.run([sys.executable, str(ROOT / 'bin/harness'), 'memory-hook'], input=json.dumps({'cwd': str(roots[1])}), env=self.env, capture_output=True, text=True)
        self.assertNotIn('project one fact', result.stdout)

    def fake_cli(self, name='codex', body=None):
        path = self.base / 'fake bin' / name
        self.put(path, '#!' + sys.executable + '\n' + (body or 'import sys,os,json\nprint(json.dumps({"args":sys.argv[1:],"key":os.environ.get("DEEPSEEK_API_KEY")}))\nsys.exit(23)\n'))
        path.chmod(0o755)
        self.env['PATH'] = str(path.parent) + ':' + self.env['PATH']
        return path

    def test_bash_zsh_launch_profile_args_status_and_parent_environment(self):
        self.fake_cli(); self.run_h('install', 'codex')
        self.run_h('use', 'deepseek')
        missing = self.run_h('launch', 'codex', ok=False)
        self.assertIn('DEEPSEEK_API_KEY', missing.stderr)
        self.put(self.user / '.config/harness/secrets.env', 'DEEPSEEK_API_KEY=local-test\n')
        (self.user / '.config/harness/secrets.env').chmod(0o600)
        import shlex
        for shell in ['bash', 'zsh']:
            script = 'source ' + shlex.quote(str(ROOT / 'shell/harness.sh')) + '\ncodex "space arg" \'literal $value\'\nharness_result=$?\nprintf "parent=%s status=%s\\n" "${DEEPSEEK_API_KEY-unset}" "$harness_result"\n'
            r = subprocess.run([shell, '-c', script], env=self.env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(r.stdout.startswith('{'), r.stdout + r.stderr)
            output = json.loads(r.stdout.splitlines()[0])
            self.assertEqual(output['args'][-2:], ['space arg', 'literal $value'])
            self.assertIn('-c', output['args'])
            self.assertIn('model="deepseek-flash"', output['args'])
            self.assertEqual(output['key'], 'local-test'); self.assertIn('parent=unset status=23', r.stdout)
            r = subprocess.run([shell, '-c', 'source ' + shlex.quote(str(ROOT / 'shell/harness.sh')) + '; HARNESS_PROFILE=native codex "a b"'], env=self.env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 23, r.stderr)
            self.assertEqual(json.loads(r.stdout)['args'], ['a b'])
            self.assertIsNone(json.loads(r.stdout)['key'])

    def test_subagent_preserves_repository_instructions(self):
        self.fake_cli()
        project = self.base / 'project'; project.mkdir()
        instruction = project / 'AGENTS.md'; instruction.write_text('repository contract')
        r = subprocess.run([str(ROOT / 'bin/harness-subagent'), 'explore', 'Find entrypoint', '--cli', 'codex'], cwd=project, env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 23, r.stderr)
        self.assertEqual(instruction.read_text(), 'repository contract')
        args = json.loads(r.stdout)['args']
        self.assertIn('read-only', args); self.assertNotIn('--full-auto', args); self.assertIn('Role instructions', args[-1])

    def test_subagent_profile_is_local_and_preserves_task_and_exit_status(self):
        self.run_h('install', 'codex')
        self.run_h('use', 'native')
        self.env.update(HARNESS_PROFILE='native', DEEPSEEK_API_KEY='worker-test-key')
        prompt = 'Inspect "a b"\nReturn literal $value and `text`.'
        for cli, expected in [('codex', ['-c', 'model="deepseek-flash"']),
                              ('claude', ['--model', 'deepseek-flash']),
                              ('opencode', ['--model', 'deepseek/deepseek-flash'])]:
            with self.subTest(cli=cli):
                self.fake_cli(cli)
                result = subprocess.run([str(ROOT / 'bin/harness-subagent'), 'worker', prompt,
                                         '--cli', cli, '--profile', 'deepseek',
                                         '--sandbox', 'workspace-write'],
                                        env=self.env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 23, result.stderr)
                output = json.loads(result.stdout)
                self.assertEqual(output['args'][:2], expected)
                self.assertIn(prompt, output['args'][-1])
                self.assertEqual(output['key'], 'worker-test-key')
                if cli == 'codex':
                    self.assertIn('workspace-write', output['args'])
                self.assertEqual((self.state / 'active').read_text(), 'native\n')
                self.assertEqual(self.env['HARNESS_PROFILE'], 'native')
        parent = self.run_h('launch', 'codex', '--', 'parent', ok=False)
        self.assertEqual(parent.returncode, 23)
        self.assertEqual(json.loads(parent.stdout)['args'], ['parent'])

    def test_subagent_invalid_options_and_unavailable_profile_fail(self):
        self.fake_cli()
        for options, expected in [(['--profile'], 'argument --profile: expected one argument'),
                                  (['--cli'], 'argument --cli: expected one argument'),
                                  (['--sandbox', 'unsafe'], 'argument --sandbox: invalid choice'),
                                  (['--profile', 'unknown'], 'unknown profile'),
                                  (['--profile', 'deepseek'], 'DEEPSEEK_API_KEY')]:
            with self.subTest(options=options):
                result = subprocess.run([str(ROOT / 'bin/harness-subagent'), 'worker', 'Task',
                                         '--cli', 'codex', *options],
                                        env=self.env, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(expected, result.stderr)
                self.assertFalse(result.stdout)
                self.assertFalse((self.state / 'active').exists())

    def test_delegation_advertisement_overlays_and_disable(self):
        self.run_h('install', 'codex')
        self.run_h('install', 'claude')
        paths = [self.codex / 'AGENTS.md', self.user / '.claude/CLAUDE.md',
                 self.build / 'AGENTS.md']
        for path in paths:
            self.assertIn('`deepseek`: deepseek-flash', path.read_text())
        self.config({'delegation': {'profiles': ['qwen']},
                     'profiles': {'qwen': {'model': 'custom-worker'}}})
        self.run_h('install', 'codex')
        instructions = (self.codex / 'AGENTS.md').read_text()
        self.assertIn('`qwen`: custom-worker', instructions)
        self.assertNotIn('`deepseek`:', instructions)
        self.config({'delegation': {'profiles': []}})
        self.run_h('install', 'codex')
        self.assertNotIn('## Delegation', (self.codex / 'AGENTS.md').read_text())
        for profiles in ['deepseek', [1], ['unknown']]:
            self.config({'delegation': {'profiles': profiles}})
            before = self.tree()
            self.assertNotEqual(self.run_h('install', 'codex', ok=False).returncode, 0)
            self.assertEqual(self.tree(), before)

    def test_cancellation_reaches_launched_process(self):
        import shlex
        ready = self.base / 'ready'
        self.fake_cli(body='import pathlib,time\npathlib.Path(' + repr(str(ready)) + ').write_text("ready")\ntime.sleep(30)\n')
        for shell in ['bash', 'zsh']:
            for sig in [signal.SIGINT, signal.SIGTERM]:
                ready.unlink(missing_ok=True)
                proc = subprocess.Popen([shell, '-c', 'source ' + shlex.quote(str(ROOT / 'shell/harness.sh')) + '; codex'], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
                try:
                    deadline = time.monotonic() + 10
                    while not ready.exists() and proc.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue(ready.exists(), 'launcher did not reach the fake CLI')
                    os.killpg(proc.pid, sig)
                    proc.communicate(timeout=5)
                    self.assertIn(proc.returncode, [-sig, 128 + sig])
                finally:
                    if proc.poll() is None:
                        os.killpg(proc.pid, signal.SIGKILL); proc.communicate()

    def test_existing_symlink_and_later_owned_edit_are_preserved(self):
        destination = self.base / 'user-skill'; self.put(destination / 'SKILL.md', 'my planning')
        link = self.user / '.agents/skills/planning'; link.parent.mkdir(parents=True)
        link.symlink_to(destination)
        self.run_h('install', 'codex', ok=False)
        self.assertEqual(link.resolve(), destination)
        profile_path = self.codex / 'harness_deepseek.config.toml'
        profile = tomlkit.parse(profile_path.read_text()); profile['model'] = 'user-changed'
        profile_path.write_text(tomlkit.dumps(profile))
        result = self.run_h('rollback', ok=False)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(tomlkit.parse(profile_path.read_text())['model'], 'user-changed')
        self.assertTrue(link.is_symlink())

    def test_read_only_build_check_and_environment_priority(self):
        self.run_h('build', '--check', ok=False)
        self.assertFalse(self.user.exists())
        self.fake_cli()
        self.run_h('install', 'codex'); self.run_h('use', 'deepseek')
        secrets = self.user / '.config/harness/secrets.env'
        self.put(secrets, 'DEEPSEEK_API_KEY=file-value\n'); secrets.chmod(0o600)
        self.env['DEEPSEEK_API_KEY'] = 'env-value'
        result = self.run_h('launch', 'codex', ok=False)
        self.assertEqual(json.loads(result.stdout)['key'], 'env-value')
        self.env['HARNESS_PROFILE'] = 'unknown'
        self.assertNotEqual(self.run_h('launch', 'codex', ok=False).returncode, 0)

    def test_claude_and_opencode_install_preserves_user_settings(self):
        self.put(self.user / '.claude/settings.json', '{"model":"user-claude","hooks":{"Stop":[{"hooks":[{"type":"command","command":"existing"}]}]}}')
        self.put(self.user / '.config/opencode/opencode.json', '{"model":"user/model","mcp":{"existing":{"type":"local","command":["tool"]}}}')
        self.run_h('install', 'claude'); self.run_h('install', 'opencode')
        self.assertEqual(json.loads((self.user / '.claude/settings.json').read_text())['model'], 'user-claude')
        oc = json.loads((self.user / '.config/opencode/opencode.json').read_text())
        self.assertEqual(oc['model'], 'user/model'); self.assertIn('existing', oc['mcp'])
        self.assertTrue((self.user / '.config/opencode/plugins/harness-hooks.ts').is_symlink())
        self.run_h('rollback')

    def test_catalog_profiles_neutrality_and_other_renderers(self):
        self.run_h('build')
        self.run_h('build', '--check')
        doc = tomlkit.parse((self.build / 'codex/deepseek.config.toml').read_text())
        profile = doc
        self.assertEqual(profile['model'], 'deepseek-flash')
        self.assertFalse(profile['features']['code_mode']['enabled'])
        self.assertEqual(doc['model_providers']['harness_deepseek']['base_url'], 'https://api.deepseek.com')
        self.assertEqual(doc['model_providers']['harness_deepseek']['env_key'], 'DEEPSEEK_API_KEY')
        cat = json.loads((self.build / 'codex/deepseek.models.json').read_text())['models'][0]
        self.assertIn('image', cat['input_modalities']); self.assertEqual(cat['context_window'], 1048576)
        for p in (self.build).rglob('*'):
            if p.is_file():
                for forbidden in ['/home/ec2-user', '~/harness'] + [t.strip().lower() for t in os.environ.get('HARNESS_PRIVATE_TERMS', '').split(',') if t.strip()]:
                    self.assertNotIn(forbidden, p.read_text().lower())
        oc = json.loads((self.build / 'opencode/opencode.json').read_text())
        self.assertEqual(set(oc['provider']), {'zhipu', 'moonshot', 'deepseek', 'dashscope', 'vllm', 'litellm'})
        self.assertEqual(json.loads((self.build / 'claude/mcp.json').read_text()), {})

    def test_relocation_and_target_doctor(self):
        self.fake_cli(body='import sys\nsys.exit(0)\n')
        relocated = self.base / 'checkout with spaces'
        shutil.copytree(ROOT, relocated, ignore=shutil.ignore_patterns('.git', '__pycache__', '.venv', 'dist', '*.egg-info'))
        self.run_h('install', 'codex', root=relocated)
        self.run_h('doctor', '--target', 'codex', root=relocated)
        moved = self.base / 'moved checkout'; relocated.rename(moved)
        self.run_h('install', 'codex', root=moved)
        self.assertFalse((self.user / '.local/bin/harness').exists())
        self.assertFalse((self.user / '.zshrc').exists())
        self.assertEqual((self.user / '.agents/skills/planning').resolve(), moved / 'src/harness_cli/resources/skills/planning')
        self.run_h('doctor', '--target', 'codex', root=moved)

    def test_doctor_reports_launcher_missing_from_path(self):
        self.fake_cli(body='import sys\nsys.exit(0)\n')
        self.run_h('install', 'codex')
        launchers = self.user / '.local/bin'
        launchers.mkdir(parents=True, exist_ok=True)
        for name in ('harness', 'harness-subagent'):
            (launchers / name).write_text('#!/bin/sh\nexit 0\n')
            (launchers / name).chmod(0o755)
        stripped = os.pathsep.join(part for part in self.env['PATH'].split(os.pathsep) if part != str(launchers))
        missing = self.run_h('doctor', ok=False, env={**self.env, 'PATH': stripped})
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn(f'{launchers} is not on PATH', missing.stdout)
        self.assertFalse((self.user / '.zshrc').exists())
        exposed = self.run_h('doctor', env={**self.env, 'PATH': os.pathsep.join([str(launchers), stripped])})
        self.assertEqual(exposed.returncode, 0)
        self.assertIn('package launcher reachable on PATH', exposed.stdout)

    def test_install_warns_when_launcher_dir_is_missing_from_path(self):
        launchers = self.user / '.local/bin'
        launchers.mkdir(parents=True, exist_ok=True)
        (launchers / 'harness').write_text('#!/bin/sh\nexit 0\n')
        (launchers / 'harness').chmod(0o755)
        stripped = os.pathsep.join(part for part in self.env['PATH'].split(os.pathsep) if part != str(launchers))
        env = {**self.env, 'PATH': stripped}
        installed = self.run_h('install', 'codex', env=env)
        self.assertIn(f'{launchers} is not on PATH', installed.stderr)
        self.assertIn('warn:', installed.stderr)
        quiet = self.run_h('install', 'codex', '--dry-run', env=env)
        self.assertNotIn('warn:', quiet.stderr)


if __name__ == '__main__':
    unittest.main(verbosity=2)
