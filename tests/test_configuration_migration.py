"""Exercise migration through public CLI commands without touching live configuration."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from harness_cli.managed import Installation


class ConfigurationMigrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.source = self.root / 'checkout'
        self.config = self.root / 'config'
        self.state = self.root / 'state'
        self.data = self.root / 'data'
        self.project = self.root / 'project'
        self.project.mkdir()
        self.env = {**os.environ, 'HOME': str(self.root), 'HARNESS_USER_HOME': str(self.root),
                    'HARNESS_HOME': str(self.config), 'HARNESS_STATE_DIR': str(self.state),
                    'HARNESS_DATA_DIR': str(self.data), 'HARNESS_BUILD_DIR': str(self.root / 'cache'),
                    'PYTHONPATH': str(Path(__file__).resolve().parents[1] / 'src'),
                    'HARNESS_PROFILE': 'native'}
        self.put(self.source / 'harness.yaml', 'schema_version: 1\nclaude:\n  model: preserved-model\n')
        self.put(self.source / 'providers.yaml', 'profiles:\n  native: {provider: native}\n')

    def put(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def run_cli(self, *args, expected=0):
        result = subprocess.run([sys.executable, '-m', 'harness_cli', *map(str, args)],
                                env=self.env, cwd=self.project, text=True, capture_output=True)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def snapshot(self):
        return {str(p.relative_to(self.root)): ('link', os.readlink(p)) if p.is_symlink() else ('file', p.read_bytes()) if p.is_file() else ('dir',)
                for p in self.root.rglob('*')}

    def memory_path(self):
        return Path(self.run_cli('memory-path', '--cwd', self.project).stdout.strip())

    def package_receipt(self, path, managed, before='original', after='installed'):
        def state(text):
            return {'kind': 'file', 'value': base64.b64encode(text.encode()).decode(), 'mode': 0o600}
        return self.put(path, json.dumps({'version': 1, 'targets': {
            'codex': {str(managed): {'before': state(before), 'after': state(after)}}}}))

    def test_preview_writes_nothing_and_apply_preserves_settings_sessions_and_mapped_memory(self):
        self.put(self.source / 'instructions/agent.md', 'custom instructions')
        self.put(self.source / 'secrets.env', 'PRIVATE_KEY=never-copy')
        legacy_memory = self.put(self.source / 'memory/legacy/MEMORY.md', 'durable fact').parent
        self.put(self.source / 'legacy/private.md', 'never-copy')
        old_state = self.root / 'old-state'
        session = json.dumps({'backend': 'codex', 'native_session': 'native-id', 'profile': 'native'})
        self.put(old_state / 'chat/hs-kept/state.json', session)
        self.put(old_state / 'handoffs/project/context.md', 'handoff')
        self.put(old_state / 'active', 'native')
        mapping = self.put(self.root / 'mapping.json', json.dumps({str(legacy_memory): str(self.project)}))
        args = ['migrate', '--from', self.source, '--state-from', old_state, '--memory-map', mapping]
        before = self.snapshot()
        self.run_cli(*args)
        self.assertEqual(before, self.snapshot())
        self.run_cli(*args, '--apply')
        self.assertEqual((self.config / 'harness.yaml').read_bytes(), (self.source / 'harness.yaml').read_bytes())
        self.assertEqual((self.config / 'instructions/agent.md').read_text(), 'custom instructions')
        self.assertEqual((self.state / 'chat/hs-kept/state.json').read_text(), session)
        self.assertEqual((self.state / 'handoffs/project/context.md').read_text(), 'handoff')
        self.assertEqual((self.memory_path() / 'MEMORY.md').read_text(), 'durable fact')
        self.assertFalse((self.config / 'secrets.env').exists())
        self.assertFalse((self.config / 'legacy').exists())
        self.assertFalse((self.config / 'memory').exists())
        self.assertEqual((legacy_memory / 'MEMORY.md').read_text(), 'durable fact')

    def test_standalone_knowledge_migration_works_with_existing_package_configuration(self):
        self.put(self.config / 'harness.yaml', 'existing settings')
        source = self.put(self.source / 'memory/legacy/MEMORY.md', 'project fact').parent
        mapping = self.put(self.root / 'knowledge-map.json', json.dumps({str(source): str(self.project)}))
        lessons = self.put(self.source / 'lessons.md', 'reusable lesson')
        args = ['migrate-knowledge', '--memory-map', mapping, '--lessons-from', lessons]
        before = self.snapshot()
        self.run_cli(*args)
        self.assertEqual(before, self.snapshot())
        self.run_cli(*args, '--apply')
        self.assertEqual((self.config / 'harness.yaml').read_text(), 'existing settings')
        self.assertEqual((self.memory_path() / 'MEMORY.md').read_text(), 'project fact')
        self.assertEqual((self.data / 'lessons/lessons.md').read_text(), 'reusable lesson')
        self.assertEqual(lessons.read_text(), 'reusable lesson')
        before = self.snapshot()
        self.run_cli(*args, '--apply')
        self.assertEqual(before, self.snapshot())

    def test_unmapped_legacy_memory_is_never_inferred_by_name(self):
        self.put(self.source / 'memory/project/MEMORY.md', 'old fact')
        self.run_cli('migrate', '--from', self.source, '--apply')
        self.assertFalse(self.data.exists())
        self.assertFalse((self.config / 'memory').exists())

    def test_memory_conflict_aborts_configuration_and_session_copy(self):
        source = self.put(self.source / 'memory/old/MEMORY.md', 'old fact').parent
        self.put(self.memory_path() / 'MEMORY.md', 'current fact')
        mapping = self.put(self.root / 'map.json', json.dumps({str(source): str(self.project)}))
        before = self.snapshot()
        result = self.run_cli('migrate', '--from', self.source, '--memory-map', mapping, '--apply', expected=1)
        self.assertIn('differs', result.stderr)
        self.assertEqual(before, self.snapshot())

    def test_configuration_conflict_aborts_without_changing_existing_data(self):
        self.put(self.config / 'harness.yaml', 'user settings')
        before = self.snapshot()
        for apply in ([], ['--apply']):
            self.run_cli('migrate', '--from', self.source, *apply, expected=1)
            self.assertEqual(before, self.snapshot())

    def test_selected_source_directory_symlink_is_rejected_without_copy(self):
        external = self.put(self.root / 'external/skill/SKILL.md', 'outside source').parents[1]
        (self.source / 'skills').symlink_to(external)
        before = self.snapshot()
        for apply in ([], ['--apply']):
            self.run_cli('migrate', '--from', self.source, *apply, expected=1)
            self.assertEqual(before, self.snapshot())

    def test_state_ancestor_file_conflict_is_detected_before_configuration_copy(self):
        old_state = self.root / 'old-state'
        self.put(old_state / 'chat/hs-kept/state.json', '{}')
        self.put(self.state / 'chat', 'user file')
        before = self.snapshot()
        for apply in ([], ['--apply']):
            self.run_cli('migrate', '--from', self.source, '--state-from', old_state, *apply, expected=1)
            self.assertEqual(before, self.snapshot())

    def test_missing_explicit_receipt_is_rejected_without_copy(self):
        before = self.snapshot()
        for apply in ([], ['--apply']):
            self.run_cli('migrate', '--from', self.source, '--receipt', self.root / 'missing.json', *apply, expected=1)
            self.assertEqual(before, self.snapshot())

    def test_import_both_receipt_formats_preserves_originals_and_source_backups(self):
        managed_one = self.put(self.root / 'native/one.md', 'installed')
        first = self.package_receipt(self.root / 'package-state/installations.json', managed_one)
        backup = self.put(first.parent / 'backups/original', 'original backup')
        managed_two = self.put(self.root / 'native/two.json', '{"theme": "user"}')
        checkout_state = self.root / 'checkout-state'
        transaction = Installation(checkout_state)
        transaction.merge(managed_two, {'harness_added': True}, 'json', 'claude')
        transaction.commit()
        second = checkout_state / 'installation.json'
        original_receipts = (first.read_bytes(), second.read_bytes(), backup.read_bytes())
        before = self.snapshot()
        self.run_cli('migrate-receipts', '--from', first.parent, '--from', checkout_state)
        self.assertEqual(before, self.snapshot())
        self.run_cli('migrate-receipts', '--from', first.parent, '--from', checkout_state, '--apply')
        receipt = json.loads((self.state / 'installation.json').read_text())
        self.assertEqual(receipt['originals'][str(managed_one)]['text'], 'original')
        self.assertEqual(receipt['originals'][str(managed_two)]['text'], '{"theme": "user"}')
        self.assertEqual(original_receipts, (first.read_bytes(), second.read_bytes(), backup.read_bytes()))
        self.assertEqual(len(list((self.state / 'migrations').glob('*.json'))), 2)
        before = self.snapshot()
        self.run_cli('migrate-receipts', '--from', first.parent, '--from', checkout_state, '--apply')
        self.assertEqual(before, self.snapshot())

    def test_conflicting_receipts_rejected_before_any_archive_or_receipt_write(self):
        managed = self.put(self.root / 'native/config.md', 'installed')
        first = self.package_receipt(self.root / 'first.json', managed)
        second = self.package_receipt(self.root / 'second.json', managed, before='different original')
        before = self.snapshot()
        for apply in ([], ['--apply']):
            result = self.run_cli('migrate-receipts', '--from', first, '--from', second, *apply, expected=1)
            self.assertIn('Conflicting', result.stderr)
            self.assertEqual(before, self.snapshot())

    def test_uninstall_after_receipt_migration_preserves_user_edits(self):
        managed = self.put(self.root / 'native/config.md', 'installed')
        receipt = self.package_receipt(self.root / 'old.json', managed)
        self.run_cli('migrate-receipts', '--from', receipt, '--apply')
        managed.write_text('user edit')
        self.run_cli('uninstall', 'codex', expected=1)
        self.assertEqual(managed.read_text(), 'user edit')
        self.assertTrue(receipt.exists())


if __name__ == '__main__':
    unittest.main()
