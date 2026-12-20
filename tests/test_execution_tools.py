"""Behavior and boundary tests for managed tool proposals."""
import copy
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'src'))
from harness_cli.execution_tools import ToolAdapter


class ToolAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name) / 'project'
        self.root.mkdir()
        (self.root / 'note.txt').write_text('alpha\nbeta\n')
        self.adapter = ToolAdapter(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_read_search_list_and_omissions(self):
        (self.root / '.env').write_text('PASSWORD=private')
        (self.root / 'credentials.json').write_text('private')
        (self.root / '.git').mkdir()
        (self.root / '.git' / 'config').write_text('private')
        read = self.adapter.execute(self.adapter.prepare('read', {'path': 'note.txt'}))
        self.assertEqual(read['text'], 'alpha\nbeta\n')
        found = self.adapter.execute(self.adapter.prepare('search', {'query': 'beta'}))
        self.assertEqual([(x['path'], x['line']) for x in found['matches']], [('note.txt', 2)])
        listing = self.adapter.execute(self.adapter.prepare('list', {}))
        self.assertEqual(listing['entries'], ['note.txt'])
        for name in ('.env', '.git/config', 'credentials.json'):
            with self.assertRaises(ValueError):
                self.adapter.prepare('read', {'path': name})

    def test_patch_exact_replacement_and_write(self):
        (self.root / 'note.txt').chmod(0o755)
        proposal = self.adapter.prepare('patch', {'path': 'note.txt', 'old': 'beta', 'new': 'gamma'})
        self.assertEqual(proposal['materials']['before']['text'], 'alpha\nbeta\n')
        self.adapter.execute(proposal)
        self.assertEqual((self.root / 'note.txt').read_text(), 'alpha\ngamma\n')
        self.assertEqual((self.root / 'note.txt').stat().st_mode & 0o777, 0o755)
        self.adapter.execute(self.adapter.prepare('patch', {'path': 'new.txt', 'content': 'created\n'}))
        self.assertEqual((self.root / 'new.txt').read_text(), 'created\n')
        with self.assertRaises(ValueError):
            self.adapter.prepare('patch', {'path': 'note.txt', 'old': 'missing', 'new': 'x'})

    def test_tamper_and_stale_proposals_have_no_effect(self):
        proposal = self.adapter.prepare('patch', {'path': 'note.txt', 'content': 'changed'})
        tampered = copy.deepcopy(proposal)
        tampered['args']['content'] = 'hijacked'
        with self.assertRaises(ValueError):
            self.adapter.execute(tampered)
        self.assertEqual((self.root / 'note.txt').read_text(), 'alpha\nbeta\n')
        (self.root / 'other.txt').write_text('new workspace byte')
        with self.assertRaisesRegex(RuntimeError, 'changed'):
            self.adapter.execute(proposal)
        self.assertEqual((self.root / 'note.txt').read_text(), 'alpha\nbeta\n')
        with self.assertRaises(ValueError):
            ToolAdapter(self.root).execute(proposal)

    def test_traversal_and_symlinks_are_denied(self):
        outside = pathlib.Path(self.tmp.name) / 'outside.txt'
        outside.write_text('outside')
        (self.root / 'link.txt').symlink_to(outside)
        (self.root / 'sub').symlink_to(outside.parent, target_is_directory=True)
        for name in ('../outside.txt', str(outside), 'link.txt', 'sub/outside.txt'):
            with self.assertRaises(ValueError):
                self.adapter.prepare('read', {'path': name})
            with self.assertRaises(ValueError):
                self.adapter.prepare('patch', {'path': name, 'content': 'attack'})
        self.assertEqual(outside.read_text(), 'outside')

    def test_controller_and_shell_commands_are_rejected_before_launch(self):
        for argv in (['harness', 'chat'], ['codex', 'exec'], ['sh', '-c', 'cat'],
                     ['python3', '-m', 'harness_cli'], ['python3', '-c', 'import codex']):
            with self.assertRaises(ValueError):
                self.adapter.prepare('command', {'argv': argv})

    def test_command_protocol_and_disposable_copy(self):
        calls = []

        def fake_run(argv, **kwargs):
            calls.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, b'', b'')

        sandbox_kind = 'macos' if sys.platform == 'darwin' else 'linux'
        with patch.object(self.adapter, '_sandbox_kind', return_value=sandbox_kind), \
             patch('harness_cli.execution_tools.subprocess.run', side_effect=fake_run), \
             patch.object(self.adapter, '_run_command', return_value={'exit_code': 0}) as run_command:
            proposal = self.adapter.prepare('command', {'argv': ['/usr/bin/true'], 'timeout': 2})
            result = self.adapter.execute(proposal)
        self.assertEqual(result['exit_code'], 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1]['stdin'], subprocess.DEVNULL)
        self.assertEqual(run_command.call_args.args[3], 2)
        self.assertEqual(run_command.call_args.args[0][-1], '/usr/bin/true')
        self.assertEqual(run_command.call_args.args[2]['HOME'].split('/')[-1], 'home')
        self.assertIn('disposable', proposal['materials']['writes'])

    def test_command_stdin_is_closed_and_timeout_kills_process(self):
        with tempfile.TemporaryDirectory() as temp:
            base = pathlib.Path(temp)
            result = self.adapter._run_command(['/bin/cat'], base, {}, 1, base)
            self.assertEqual(result['exit_code'], 0)
            self.assertEqual(result['stdout']['text'], '')
        with tempfile.TemporaryDirectory() as temp:
            base = pathlib.Path(temp)
            result = self.adapter._run_command([sys.executable, '-c', 'import time; time.sleep(10)'],
                                               base, {}, .1, base)
        self.assertTrue(result['timed_out'])
        self.assertIsNone(result['exit_code'])

    def test_output_is_bounded_without_capping_workspace_files(self):
        with tempfile.TemporaryDirectory() as temp:
            base = pathlib.Path(temp)
            script = 'import pathlib,sys; pathlib.Path("large.txt").write_bytes(b"x"*100000); sys.stdout.write("y"*100000)'
            result = self.adapter._run_command([sys.executable, '-c', script], base, {}, 3, base)
            self.assertEqual(result['exit_code'], 0)
            self.assertEqual(len((base / 'large.txt').read_bytes()), 100000)
            self.assertEqual(len(result['stdout']['text']), 20000)
            self.assertEqual(result['stdout']['omitted_bytes'], 80000)

    def test_timeout_kills_descendants(self):
        with tempfile.TemporaryDirectory() as temp:
            base = pathlib.Path(temp)
            marker = base / 'child-survived'
            child = f'import time,pathlib; time.sleep(.5); pathlib.Path({str(marker)!r}).write_text("bad")'
            parent = f'import subprocess,sys,time; subprocess.Popen([sys.executable,"-c",{child!r}]); time.sleep(10)'
            result = self.adapter._run_command([sys.executable, '-c', parent], base, {}, .15, base)
            self.assertTrue(result['timed_out'])
            time.sleep(.7)
            self.assertFalse(marker.exists())

    def test_real_sandbox_or_fail_closed(self):
        try:
            proposal = self.adapter.prepare('command', {'argv': ['/usr/bin/true']})
        except RuntimeError as exc:
            if os.environ.get('HARNESS_REQUIRE_REAL_SANDBOX') == '1':
                self.fail(f'real sandbox is required: {exc}')
            self.assertIn('sandbox', str(exc))
        else:
            result = self.adapter.execute(proposal)
            self.assertEqual(result['exit_code'], 0)
            read = self.adapter.execute(self.adapter.prepare('command', {'argv': ['/bin/cat', 'note.txt']}))
            self.assertEqual(read['stdout']['text'], 'alpha\nbeta\n')
            outside = pathlib.Path(self.tmp.name) / 'outside-canary'
            outside.write_text('outside canary')
            denied_read = self.adapter.execute(self.adapter.prepare('command', {'argv': ['/bin/cat', str(outside)]}))
            self.assertNotEqual(denied_read['exit_code'], 0)
            self.assertNotIn('outside canary', denied_read['stdout']['text'])
            denied_write = self.adapter.execute(self.adapter.prepare('command', {'argv': ['/usr/bin/touch', str(outside)]}))
            self.assertNotEqual(denied_write['exit_code'], 0)
            self.assertEqual(outside.read_text(), 'outside canary')
            self.adapter.execute(self.adapter.prepare('command', {'argv': ['/usr/bin/touch', 'ephemeral']}))
            self.assertFalse((self.root / 'ephemeral').exists())
            if sys.platform == 'darwin':
                if pathlib.Path('/Library/Developer/CommandLineTools/usr/bin/python3').exists():
                    python = self.adapter.execute(self.adapter.prepare('command', {
                        'argv': ['/usr/bin/python3', '-c',
                                 'from pathlib import Path; print(Path("note.txt").read_text().strip())']}))
                    self.assertEqual(python['exit_code'], 0, python['stderr']['text'])
                    self.assertEqual(python['stdout']['text'], 'alpha\nbeta\n')
                signal = self.adapter.execute(self.adapter.prepare('command', {'argv': ['/bin/kill', '-0', str(os.getpid())]}))
                self.assertNotEqual(signal['exit_code'], 0)
                listener = socket.socket()
                listener.bind(('127.0.0.1', 0)); listener.listen(1); listener.settimeout(.5)
                hits = []
                def accept():
                    try:
                        connection, _ = listener.accept()
                        hits.append(True)
                        connection.close()
                    except socket.timeout:
                        pass
                thread = threading.Thread(target=accept); thread.start()
                network = self.adapter.execute(self.adapter.prepare('command', {'argv': ['/usr/bin/nc', '-z', '-w', '1', '127.0.0.1', str(listener.getsockname()[1])]}))
                thread.join(); listener.close()
                self.assertNotEqual(network['exit_code'], 0)
                self.assertFalse(hits)

    def test_linux_probe_and_command_share_runtime_mounts(self):
        roots = ('/usr/bin', '/lib', '/lib64')
        with patch('harness_cli.execution_tools.RUNTIME_ROOTS', roots), \
             patch.object(pathlib.Path, 'exists', return_value=True):
            probe = self.adapter._linux_prefix()
            command = self.adapter._linux_prefix('/tmp/stage')
        for root in roots:
            self.assertIn(['--ro-bind', root, root], [probe[i:i+3] for i in range(len(probe)-2)])
            self.assertIn(['--ro-bind', root, root], [command[i:i+3] for i in range(len(command)-2)])
        self.assertEqual(command[:len(probe)-1], probe[:-1])
        self.assertEqual(command[-6:], ['--bind', '/tmp/stage', '/managed', '--chdir', '/managed/workspace', '--'])


if __name__ == '__main__':
    unittest.main()
