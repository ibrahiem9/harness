"""Canonical project knowledge and explicit, non-destructive synchronization."""
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from harness_cli import core, memory


class MemoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data = self.root / 'data'
        self.project = self.root / 'project'
        self.project.mkdir()
        for target, value in [('DATA', self.data)]:
            patcher = patch.object(memory, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(core, 'cfg', return_value=({'memory': {'max_inject_bytes': 12}}, {}, {}, {}))
        self.config = patcher.start()
        self.addCleanup(patcher.stop)

    def git(self, *args):
        result = subprocess.run(['git', *map(str, args)], check=True, capture_output=True, text=True)
        return result.stdout.strip()

    def put(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def snapshot(self):
        return {str(p.relative_to(self.root)): ('link', os.readlink(p)) if p.is_symlink() else ('file', p.read_bytes()) if p.is_file() else ('dir',)
                for p in self.root.rglob('*')}

    def hook(self, project):
        output = io.StringIO()
        with patch('sys.stdin', io.StringIO(json.dumps({'cwd': str(project)}))), patch('sys.stdout', output):
            self.assertEqual(memory.memory_hook(), 0)
        return json.loads(output.getvalue())['hookSpecificOutput']['additionalContext']

    def mapping(self, mappings):
        return self.put(self.root / 'mapping.json', json.dumps(mappings))

    def sync(self, mappings, *args):
        filename = self.mapping(mappings)
        with patch('sys.stdout', io.StringIO()):
            return memory.sync_main(['--map', str(filename), *args])

    def test_same_names_git_subdirectories_and_symlinks_have_correct_identities(self):
        one, two = self.root / 'one/project', self.root / 'two/project'
        for root in (one, two):
            root.mkdir(parents=True)
            self.git('init', '-q', root)
        nested = one / 'src'
        nested.mkdir()
        alias = self.root / 'alias'
        alias.symlink_to(one)
        self.assertNotEqual(memory.project_path(one), memory.project_path(two))
        self.assertEqual(memory.project_path(one), memory.project_path(nested))
        self.assertEqual(memory.project_path(one), memory.project_path(alias))
        self.assertFalse(self.data.exists())

    def test_nested_repository_never_inherits_parent_memory(self):
        self.git('init', '-q', self.project)
        nested = self.project / 'nested'
        nested.mkdir()
        self.git('init', '-q', nested)
        self.put(memory.project_path(self.project) / 'MEMORY.md', 'parent secret')
        self.assertNotEqual(memory.project_path(self.project), memory.project_path(nested))
        self.assertNotIn('parent secret', self.hook(nested))

    def test_worktree_identity_is_its_canonical_root(self):
        self.git('init', '-q', self.project)
        self.git('-C', self.project, '-c', 'user.name=Harness Test', '-c', 'user.email=test@example.invalid', 'commit', '-q', '--allow-empty', '-m', 'fixture')
        worktree = self.root / 'worktree'
        self.git('-C', self.project, 'worktree', 'add', '-q', '-b', 'test-worktree', worktree)
        nested = worktree / 'src'
        nested.mkdir()
        self.assertEqual(memory.project_identity(nested), worktree)
        self.assertNotEqual(memory.project_path(worktree), memory.project_path(self.project))

    def test_inherited_git_environment_cannot_select_another_project(self):
        self.git('init', '-q', self.project)
        other = self.root / 'other'
        other.mkdir()
        self.git('init', '-q', other)
        with patch.dict(os.environ, {'GIT_DIR': str(self.project / '.git'), 'GIT_WORK_TREE': str(self.project)}):
            self.assertEqual(memory.project_identity(other), other)

    def test_missing_git_uses_exact_directory_without_parent_fallback(self):
        child = self.project / 'child'
        child.mkdir()
        with patch.object(memory.subprocess, 'run', side_effect=FileNotFoundError('git')):
            self.assertEqual(memory.project_identity(child), child)
            self.assertNotEqual(memory.project_path(child), memory.project_path(self.project))
        self.assertFalse(self.data.exists())

    def test_non_repository_directory_has_no_parent_fallback(self):
        child = self.project / 'child'
        child.mkdir()
        self.put(memory.project_path(self.project) / 'MEMORY.md', 'parent secret')
        self.assertNotEqual(memory.project_path(self.project), memory.project_path(child))
        self.assertNotIn('parent secret', self.hook(child))

    def test_hook_is_read_only_and_limits_injected_bytes(self):
        before = self.snapshot()
        self.hook(self.project)
        self.assertEqual(before, self.snapshot())
        self.put(memory.project_path(self.project) / 'MEMORY.md', '12345678901éSHOULD_NOT_APPEAR')
        before = self.snapshot()
        context = self.hook(self.project)
        self.assertIn('12345678901', context)
        self.assertNotIn('SHOULD_NOT_APPEAR', context)
        self.assertNotIn('é', context)  # Never inject a partial UTF-8 character.
        self.assertEqual(before, self.snapshot())

    def test_hook_rejects_invalid_byte_limit_without_writing(self):
        self.put(memory.project_path(self.project) / 'MEMORY.md', 'fact')
        for limit in (-1, 'unlimited', True):
            self.config.return_value[0]['memory']['max_inject_bytes'] = limit
            before = self.snapshot()
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, 'non-negative integer'):
                self.hook(self.project)
            self.assertEqual(before, self.snapshot())

    def test_migration_requires_explicit_map_and_preserves_conflicting_knowledge(self):
        source = self.root / 'old-memory'
        original = self.put(source / 'MEMORY.md', 'old knowledge')
        before = self.snapshot()
        files = memory.migration_files({str(source): str(self.project)})
        self.assertEqual(files, {memory.project_path(self.project) / 'MEMORY.md': original})
        self.assertEqual(before, self.snapshot())
        self.put(memory.project_path(self.project) / 'MEMORY.md', 'new knowledge')
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'differs'):
            memory.migration_files({str(source): str(self.project)})
        self.assertEqual(before, self.snapshot())

    def test_two_legacy_sources_cannot_claim_different_content_for_one_project(self):
        first = self.put(self.root / 'first/MEMORY.md', 'one').parent
        second = self.put(self.root / 'second/MEMORY.md', 'two').parent
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'Conflicting'):
            memory.migration_files({str(first): str(self.project), str(second): str(self.project)})
        self.assertEqual(before, self.snapshot())

    def test_standalone_knowledge_preview_apply_and_repeat_preserve_configuration(self):
        config = self.put(self.root / 'configuration/harness.yaml', 'existing user settings')
        source = self.put(self.root / 'old-memory/MEMORY.md', 'project fact').parent
        lessons = self.put(self.root / 'old-lessons/nested/lessons.md', 'reusable lesson').parents[1]
        mapping = self.mapping({str(source): str(self.project)})
        before = self.snapshot()
        with patch('sys.stdout', io.StringIO()):
            self.assertEqual(memory.migrate_knowledge(mapping, lessons), 0)
        self.assertEqual(before, self.snapshot())
        with patch('sys.stdout', io.StringIO()):
            self.assertEqual(memory.migrate_knowledge(mapping, lessons, apply=True), 0)
        self.assertEqual(config.read_text(), 'existing user settings')
        self.assertEqual((memory.project_path(self.project) / 'MEMORY.md').read_text(), 'project fact')
        migrated_lesson = self.data / 'lessons/nested/lessons.md'
        self.assertEqual(migrated_lesson.read_text(), 'reusable lesson')
        self.assertEqual(migrated_lesson.stat().st_mode & 0o777, 0o600)
        self.assertEqual((source / 'MEMORY.md').read_text(), 'project fact')
        self.assertEqual((lessons / 'nested/lessons.md').read_text(), 'reusable lesson')
        before = self.snapshot()
        with patch('sys.stdout', io.StringIO()):
            self.assertEqual(memory.migrate_knowledge(mapping, lessons, apply=True), 0)
        self.assertEqual(before, self.snapshot())

    def test_single_lesson_file_keeps_basename(self):
        lesson = self.put(self.root / 'legacy/custom-lessons.md', 'lesson')
        with patch('sys.stdout', io.StringIO()):
            self.assertEqual(memory.migrate_knowledge(lessons_from=lesson, apply=True), 0)
        self.assertEqual((self.data / 'lessons/custom-lessons.md').read_text(), 'lesson')
        self.assertEqual(lesson.read_text(), 'lesson')

    def test_lesson_conflict_prevents_all_project_memory_copies(self):
        source = self.put(self.root / 'old-memory/MEMORY.md', 'fact').parent
        mapping = self.mapping({str(source): str(self.project)})
        lessons = self.put(self.root / 'old-lessons/lessons.md', 'source lesson').parent
        self.put(self.data / 'lessons/lessons.md', 'current lesson')
        before = self.snapshot()
        for apply in (False, True):
            with self.assertRaisesRegex(ValueError, 'differs'):
                memory.migrate_knowledge(mapping, lessons, apply)
            self.assertEqual(before, self.snapshot())

    def test_lesson_source_links_and_destination_links_are_rejected_before_copy(self):
        lessons = self.put(self.root / 'old-lessons/a.md', 'first').parent
        (lessons / 'z.md').symlink_to(lessons / 'a.md')
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'symlink'):
            memory.migrate_knowledge(lessons_from=lessons, apply=True)
        self.assertEqual(before, self.snapshot())
        (lessons / 'z.md').unlink()
        self.data.mkdir()
        (self.data / 'lessons').symlink_to(lessons)
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'symlink'):
            memory.migrate_knowledge(lessons_from=lessons, apply=True)
        self.assertEqual(before, self.snapshot())

    def test_knowledge_migration_requires_selection_and_refuses_overlap(self):
        with self.assertRaisesRegex(ValueError, 'requires'):
            memory.migrate_knowledge()
        lesson = self.put(self.data / 'lessons/already.md', 'lesson')
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'non-overlapping'):
            memory.migrate_knowledge(lessons_from=lesson, apply=True)
        self.assertEqual(before, self.snapshot())

    def test_sync_rejects_string_boolean_without_writes(self):
        self.config.return_value[0]['memory']['sync'] = 'false'
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'boolean'):
            memory.sync_main([])
        self.assertEqual(before, self.snapshot())

    def test_sync_is_disabled_without_explicit_configuration(self):
        self.put(memory.project_path(self.project) / 'MEMORY.md', 'fact')
        before = self.snapshot()
        with patch('sys.stdout', io.StringIO()):
            self.assertEqual(memory.sync_main([]), 0)
        self.assertEqual(before, self.snapshot())
        self.config.return_value[0]['memory']['sync'] = True
        with self.assertRaisesRegex(ValueError, 'explicit'):
            memory.sync_main([])

    def test_explicit_sync_preview_then_bidirectional_copy_is_idempotent(self):
        canonical = memory.project_path(self.project)
        native = self.root / 'native'
        self.put(canonical / 'MEMORY.md', 'index')
        self.put(native / 'details.md', 'native fact')
        mappings = [{'project': str(self.project), 'directory': str(native)}]
        self.mapping(mappings)
        before = self.snapshot()
        self.assertEqual(self.sync(mappings, '--check'), 1)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(self.sync(mappings), 0)
        self.assertEqual((canonical / 'details.md').read_text(), 'native fact')
        self.assertEqual((native / 'MEMORY.md').read_text(), 'index')
        self.assertEqual((native / 'MEMORY.md').stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.sync(mappings, '--check'), 0)

    def test_sync_conflict_validates_all_mappings_before_any_copy(self):
        canonical = memory.project_path(self.project)
        native = self.root / 'native'
        self.put(canonical / 'a-new.md', 'would copy')
        self.put(canonical / 'z-conflict.md', 'left')
        self.put(native / 'z-conflict.md', 'right')
        mappings = [{'project': str(self.project), 'directory': str(native)}]
        self.mapping(mappings)
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'conflict'):
            self.sync(mappings)
        self.assertEqual(before, self.snapshot())

    def test_sync_file_directory_conflict_is_rejected_before_any_copy(self):
        canonical = memory.project_path(self.project)
        native = self.root / 'native'
        self.put(canonical / 'a-new.md', 'would copy')
        self.put(canonical / 'z-folder/notes.md', 'nested')
        self.put(native / 'z-folder', 'user file')
        mappings = [{'project': str(self.project), 'directory': str(native)}]
        self.mapping(mappings)
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'directory|conflict'):
            self.sync(mappings)
        self.assertEqual(before, self.snapshot())

    def test_migration_refuses_symlink_destination(self):
        source = self.put(self.root / 'old/MEMORY.md', 'fact').parent
        actual = self.root / 'other'
        actual.mkdir()
        destination = memory.project_path(self.project)
        destination.parent.mkdir(parents=True)
        destination.symlink_to(actual)
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'symlink'):
            memory.migration_files({str(source): str(self.project)})
        self.assertEqual(before, self.snapshot())


if __name__ == '__main__':
    unittest.main()
