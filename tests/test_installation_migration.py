"""Ownership boundaries and migration behavior in disposable homes."""
import base64
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from harness_cli.managed import Installation, rollback
from harness_cli.migration import import_receipts


class InstallationMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / 'state'
        self.path = self.root / 'settings.json'
        self.output = contextlib.redirect_stdout(io.StringIO())
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)

    def tree(self):
        return {str(p.relative_to(self.root)): p.read_bytes() if p.is_file() else None
                for p in self.root.rglob('*')}

    def install(self, desired, target='codex'):
        tx = Installation(self.state)
        tx.merge(self.path, desired, 'json', target)
        return tx.commit()

    def test_install_and_rollback_preview_are_write_free(self):
        before = self.tree()
        tx = Installation(self.state, dry=True)
        tx.merge(self.path, {'features': {'hooks': True}}, 'json', 'codex')
        self.assertEqual(tx.commit(), 0)
        self.assertEqual(before, self.tree())
        self.install({'hooks': ['managed']})
        before = self.tree()
        self.assertEqual(rollback(self.state, dry=True), 0)
        self.assertEqual(before, self.tree())

    def test_shared_targets_release_only_their_ownership(self):
        self.install({'hooks': ['managed']}, 'codex')
        self.install({'hooks': ['managed']}, 'agents')
        self.assertEqual(rollback(self.state, target='codex'), 0)
        self.assertEqual(json.loads(self.path.read_text()), {'hooks': ['managed']})
        self.assertEqual(rollback(self.state, target='agents'), 0)
        self.assertFalse(self.path.exists())

    def test_reinstall_and_uninstall_preserve_user_edits(self):
        self.path.write_text('{"personal": true}')
        self.install({'hooks': ['managed'], 'feature': True})
        current = json.loads(self.path.read_text())
        current['extra'] = 1
        current['hooks'].append('custom')
        self.path.write_text(json.dumps(current))
        self.install({'hooks': ['new-managed'], 'feature': True})
        self.assertEqual(rollback(self.state), 0)
        self.assertEqual(json.loads(self.path.read_text()), {'personal': True, 'extra': 1, 'hooks': ['custom']})

    def test_modified_owned_field_conflicts_and_survives(self):
        self.install({'feature': True})
        self.path.write_text('{"feature": "mine"}')
        self.assertEqual(self.install({'feature': False}), 1)
        self.assertEqual(rollback(self.state), 1)
        self.assertEqual(json.loads(self.path.read_text()), {'feature': 'mine'})

    def test_migrating_checkout_receipt_preserves_original_and_backup(self):
        source = self.root / 'checkout-state'
        tx = Installation(source)
        self.path.write_text(' {"personal": true} ')
        original = self.path.read_bytes()
        tx.merge(self.path, {'hooks': ['managed']}, 'json', 'codex')
        tx.commit()
        before = self.tree()
        import_receipts([source], state=self.state)
        self.assertEqual(before, self.tree())
        source_tree = {p: p.read_bytes() for p in source.rglob('*') if p.is_file()}
        import_receipts([source], state=self.state, dry=False)
        self.assertEqual(source_tree, {p: p.read_bytes() for p in source.rglob('*') if p.is_file()})
        self.assertEqual(rollback(self.state), 0)
        self.assertEqual(self.path.read_bytes(), original)
        before = self.tree()
        import_receipts([source], state=self.state, dry=False)
        self.assertEqual(before, self.tree())

    def legacy_receipt(self, source, before, after):
        def snapshot(doc):
            return {'kind': 'file', 'mode': 0o600, 'value': base64.b64encode(json.dumps(doc).encode()).decode(), 'document': doc}
        source.write_text(json.dumps({'version': 1, 'targets': {'codex': {str(self.path): {'before': snapshot(before), 'after': snapshot(after)}}}}))

    def test_package_snapshot_migration_restores_replaced_values(self):
        source = self.root / 'install-manifest.json'
        self.legacy_receipt(source, {'setting': 'original', 'hooks': ['mine']}, {'setting': 'installed', 'hooks': ['mine', 'managed']})
        self.path.write_text('{"setting":"installed", "hooks":["mine","managed","later"], "user":true}')
        import_receipts([source], state=self.state, dry=False)
        self.assertEqual(rollback(self.state), 0)
        self.assertEqual(json.loads(self.path.read_text()), {'setting': 'original', 'hooks': ['mine', 'later'], 'user': True})

    def test_conflicting_receipts_fail_before_any_write(self):
        first, second = self.root / 'one.json', self.root / 'two.json'
        self.legacy_receipt(first, {}, {'setting': 'first'})
        self.legacy_receipt(second, {}, {'setting': 'second'})
        before = self.tree()
        for dry in (True, False):
            with self.assertRaisesRegex(ValueError, 'Conflicting'):
                import_receipts([first, second], state=self.state, dry=dry)
            self.assertEqual(before, self.tree())

    def test_disabled_migrated_overlay_restores_preinstallation_value(self):
        source = self.root / 'install-manifest.json'
        self.legacy_receipt(source, {'setting': 'original'}, {'setting': 'installed'})
        self.path.write_text('{"setting": "installed"}')
        import_receipts([source], state=self.state, dry=False)
        self.assertEqual(self.install({}), 0)
        self.assertEqual(json.loads(self.path.read_text()), {'setting': 'original'})

    def test_parent_child_ownership_overlap_rejected_within_and_between_receipts(self):
        parent = {'path': str(self.path), 'kind': 'value', 'keys': ['provider'],
                  'installed': {'model': 'owned'}, 'fmt': 'json', 'targets': ['codex']}
        child = {**parent, 'keys': ['provider', 'model'], 'installed': 'owned'}
        base = {'version': 1, 'targets': ['codex'], 'originals': {str(self.path): {}},
                'last': {str(self.path): {'text': '{"provider":{"model":"owned"}}', 'mode': 0o600}}}
        first, second = self.root / 'one.json', self.root / 'two.json'
        for combined in (True, False):
            first.write_text(json.dumps({**base, 'entries': {'parent': parent, **({'child': child} if combined else {})}}))
            second.write_text(json.dumps({**base, 'entries': {'child': child}}))
            before = self.tree()
            for dry in (True, False):
                with self.assertRaisesRegex(ValueError, 'Conflicting ownership'):
                    import_receipts([first] if combined else [first, second], state=self.state, dry=dry)
                self.assertEqual(before, self.tree())

    def test_incomplete_granular_snapshot_is_rejected_before_writes(self):
        source = self.root / 'incomplete.json'
        source.write_text(json.dumps({'version': 1, 'targets': ['codex'], 'originals': {}, 'last': {},
                                      'entries': {'bad': {'path': str(self.path), 'kind': 'link',
                                                          'installed': '/old', 'targets': ['codex']}}}))
        before = self.tree()
        with self.assertRaisesRegex(ValueError, 'Incomplete original'):
            import_receipts([source], state=self.state, dry=False)
        self.assertEqual(before, self.tree())

    def test_repointed_migrated_instruction_preserves_later_user_replacement(self):
        source = self.root / 'legacy'
        tx = Installation(source)
        tx.link(self.path, self.root / 'old-build/AGENTS.md', 'codex')
        tx.commit()
        import_receipts([source], state=self.state, dry=False)
        tx = Installation(self.state)
        tx.link(self.path, self.root / 'new-build/AGENTS.md', 'codex')
        self.assertEqual(tx.commit(), 0)
        self.assertEqual(self.path.readlink(), self.root / 'new-build/AGENTS.md')
        self.path.unlink()
        self.path.write_text('Later user instructions')
        self.assertEqual(rollback(self.state), 1)
        self.assertEqual(self.path.read_text(), 'Later user instructions')

    def test_duplicate_original_path_claims_are_not_silently_discarded(self):
        source = self.root / 'duplicate.json'
        filename = json.dumps(str(self.path))
        source.write_text('{"version":1,"targets":[],"entries":{},"last":{},"originals":{'
                          + filename + ':{},' + filename + ':{"link":"/different"}}}')
        before = self.tree()
        with self.assertRaisesRegex(ValueError, 'Conflicting duplicate receipt key'):
            import_receipts([source], state=self.state, dry=False)
        self.assertEqual(before, self.tree())


if __name__ == '__main__':
    unittest.main()
