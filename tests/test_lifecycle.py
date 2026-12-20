"""Real installed-command lifecycle in disposable user homes, without agent accounts."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from harness_cli import ownership


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="harness test ")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('HARNESS_', 'XDG_', 'CODEX_', 'CLAUDE_', 'CURSOR_'))}
        self.env.update(HOME=str(self.home), XDG_CONFIG_HOME=str(self.home/'config'), XDG_STATE_HOME=str(self.home/'state'), XDG_CACHE_HOME=str(self.home/'cache'))
        binaries = self.home/'fake-bin'
        binaries.mkdir()
        for name in ('claude', 'codex', 'cursor-agent', 'opencode'):
            executable = binaries/name
            executable.write_text('#!/bin/sh\nexit 0\n')
            executable.chmod(0o700)
        self.env['PATH'] = str(binaries) + os.pathsep + self.env.get('PATH', '')

    def run_cli(self, *args, ok=True):
        result = subprocess.run([sys.executable, '-m', 'harness_cli', *args], env=self.env, capture_output=True, text=True)
        if ok:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def tree(self):
        return {str(p.relative_to(self.home)): ('link', os.readlink(p)) if p.is_symlink() else ('file', p.read_bytes()) if p.is_file() else ('directory', None) for p in self.home.rglob('*')}

    def test_fresh_init_idempotence_and_nonmutating_checks(self):
        self.run_cli('init')
        first = self.tree()
        self.run_cli('init')
        self.assertEqual(first, self.tree())
        self.run_cli('build')
        before = self.tree()
        self.run_cli('build', '--check')
        self.run_cli('doctor')
        self.run_cli('chat', '--dry-run')
        for cli in ('claude', 'codex', 'cursor', 'opencode', 'agents'):
            self.run_cli('install', cli, '--dry-run')
        self.run_cli('uninstall', 'all', '--dry-run')
        self.assertEqual(before, self.tree())

    def test_install_uninstall_preserves_existing_settings(self):
        self.run_cli('init')
        self.run_cli('build')
        settings = self.home/'.claude/settings.json'
        settings.parent.mkdir()
        original = {'hooks': {'SessionStart': [{'hooks': [{'type': 'command', 'command': 'echo mine'}]}]}, 'personal': True}
        settings.write_text(json.dumps(original))
        self.run_cli('install', 'claude', 'settings')
        installed = json.loads(settings.read_text())
        self.assertTrue(installed['personal'])
        installed['later'] = 'keep'
        settings.write_text(json.dumps(installed))
        self.run_cli('uninstall', 'claude')
        self.assertEqual(json.loads(settings.read_text()), {**original, 'later': 'keep'})

    def test_all_targets_install_twice_and_uninstall(self):
        self.run_cli('init')
        self.run_cli('build')
        for cli in ('claude', 'codex', 'cursor', 'opencode', 'agents'):
            self.run_cli('install', cli)
            self.run_cli('install', cli)
        self.run_cli('doctor')
        self.run_cli('uninstall', 'all')
        self.assertEqual(json.loads((self.home/'state/harness/installation.json').read_text())['targets'], [])
        self.assertTrue((self.home/'config/harness/harness.yaml').is_file())

    def test_migration_preview_and_copy_excludes_runtime_and_secrets(self):
        source = self.home/'legacy'
        source.mkdir()
        (source/'harness.yaml').write_text('schema_version: 1\n')
        (source/'secrets.env').write_text('SAMPLE=do-not-copy\n')
        (source/'state').mkdir()
        (source/'state/session').write_text('private session')
        before = self.tree()
        self.run_cli('migrate', '--from', str(source))
        self.assertEqual(before, self.tree())
        self.run_cli('migrate', '--from', str(source), '--apply')
        self.assertFalse((self.home/'config/harness/secrets.env').exists())
        self.assertFalse((self.home/'config/harness/state').exists())
        self.run_cli('build')
        self.assertNotEqual(self.run_cli('migrate', '--from', str(source), '--apply', ok=False).returncode, 0)

    def test_legacy_home_and_explicit_state_overrides(self):
        self.env['HARNESS_HOME'] = str(self.home/'legacy')
        paths = json.loads(self.run_cli('paths').stdout)
        self.assertEqual(paths['state'], str(self.home/'legacy/state'))
        self.assertEqual(paths['build'], str(self.home/'legacy/build'))
        self.env['HARNESS_STATE_DIR'] = str(self.home/'sessions')
        self.env['HARNESS_BUILD_DIR'] = str(self.home/'generated')
        paths = json.loads(self.run_cli('paths').stdout)
        self.assertEqual(paths['state'], str(self.home/'sessions'))
        self.assertEqual(paths['build'], str(self.home/'generated'))
        self.assertIn(str(self.home/'sessions/chat'), self.run_cli('chat', '--dry-run').stdout)

    def test_in_place_package_receipt_upgrade_and_original_instruction_restore(self):
        self.run_cli('init')
        self.run_cli('build')
        script = '''from pathlib import Path
from harness_cli import core, ownership
path = core.CODEX / 'AGENTS.md'
path.parent.mkdir(parents=True)
path.write_text('Original user instructions')
def old_install():
    path.unlink()
    path.symlink_to(core.BUILD / 'AGENTS.md')
ownership.install('codex', [path], old_install)
'''
        result = subprocess.run([sys.executable, '-c', script], env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(self.run_cli('install', 'codex', 'agents-md', ok=False).returncode, 0)
        receipt = self.home / 'state/harness/installations.json'
        original_receipt = receipt.read_bytes()
        before = self.tree()
        self.run_cli('migrate-receipts', '--from', str(receipt))
        self.assertEqual(before, self.tree())
        self.run_cli('migrate-receipts', '--from', str(receipt), '--apply')
        self.run_cli('install', 'codex', 'agents-md')
        self.run_cli('uninstall', 'codex')
        self.assertEqual((self.home / '.codex/AGENTS.md').read_text(), 'Original user instructions')
        self.assertEqual(receipt.read_bytes(), original_receipt)

    def test_checkout_cutover_preserves_package_executable_and_later_shell_edits(self):
        script = '''from pathlib import Path
from harness_cli import core
from harness_cli.managed import Installation
source = core.HOME / 'checkout-state'
launcher = core.HOME / '.local/bin/harness'
startup = core.HOME / '.zshrc'
startup.parent.mkdir(parents=True, exist_ok=True)
startup.write_text('# Original startup\\n')
tx = Installation(source)
tx.link(launcher, core.HOME / 'old-checkout/bin/harness', 'codex')
tx.block(startup, 'source /old-checkout/shell/harness.sh', 'shell', 'codex')
tx.commit()
launcher.unlink()
launcher.write_bytes(bytes([127, 69, 76, 70, 255, 254]))
launcher.chmod(0o700)
with startup.open('a') as stream:
    stream.write('# Added later\\n')
'''
        result = subprocess.run([sys.executable, '-c', script], env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        source = self.home / 'checkout-state'
        original_receipt = (source / 'installation.json').read_bytes()
        launcher = self.home / '.local/bin/harness'
        package_binary = launcher.read_bytes()
        self.run_cli('migrate-receipts', '--from', str(source), '--apply')
        before = self.tree()
        self.run_cli('install', 'codex', '--dry-run')
        self.assertEqual(before, self.tree())
        self.run_cli('install', 'codex')
        self.assertEqual(launcher.read_bytes(), package_binary)
        self.assertEqual((self.home / '.zshrc').read_text(), '# Original startup\n# Added later\n')
        self.run_cli('uninstall', 'all')
        self.assertEqual(launcher.read_bytes(), package_binary)
        self.assertEqual((source / 'installation.json').read_bytes(), original_receipt)


class OwnershipTests(unittest.TestCase):
    def test_reinstall_keeps_user_edits_outside_owned_keys(self):
        with tempfile.TemporaryDirectory() as td, patch.object(ownership, 'STATE', Path(td)/'state'):
            path = Path(td)/'config.json'
            path.write_text('{"original": true}')
            def write(value):
                return lambda: path.write_text(json.dumps(value))
            ownership.install('test', [path], write({'original': True, 'hook': 'A'}))
            path.write_text(json.dumps({'original': True, 'hook': 'A', 'user_added': True}))
            ownership.install('test', [path], write({'original': True, 'hook': 'B', 'user_added': True}))
            self.assertEqual(ownership.uninstall('test'), 0)
            self.assertEqual(json.loads(path.read_text()), {'original': True, 'user_added': True})

    def test_user_modified_owned_value_preserved(self):
        with tempfile.TemporaryDirectory() as td, patch.object(ownership, 'STATE', Path(td)/'state'):
            path = Path(td)/'config.json'
            ownership.install('test', [path], lambda: path.write_text('{"hook": "A"}'))
            path.write_text('{"hook": "custom"}')
            self.assertEqual(ownership.uninstall('test'), 1)
            self.assertEqual(json.loads(path.read_text()), {'hook': 'custom'})

    def test_duplicate_list_entries_only_remove_owned_occurrence(self):
        value, conflict = ownership.restore_value([], ['hook'], ['hook', 'hook', 'mine'])
        self.assertEqual(value, ['hook', 'mine'])
        self.assertFalse(conflict)


if __name__ == '__main__':
    unittest.main()
