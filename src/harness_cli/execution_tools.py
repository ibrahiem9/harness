"""Narrow, reviewable tools for a managed coding session.

The approval token is local to one adapter instance.  Every operation is
serialized and checked against the workspace state that was shown to the
reviewer.  Commands run on a filtered copy, never on the controller's files.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import selectors
import signal
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


MAX_FILE = 2_000_000
MAX_WORKSPACE = 60_000_000
MAX_OUTPUT = 20_000
BLOCKED_NAMES = {'.git', '.ssh', '.aws', '.config', '.codex', '.agents', '.venv',
                 'node_modules', '__pycache__', 'credentials', 'secrets',
                 'id_rsa', 'id_ed25519', 'auth.json'}
BLOCKED_SUFFIXES = ('.pem', '.key', '.p12', '.pfx', '.kdbx')
BLOCKED_EXECUTABLES = {'harness', 'harness-subagent', 'handoff', 'codex',
                       'claude', 'gemini', 'cursor', 'opencode', 'aider'}
RUNTIME_ROOTS = ('/usr/bin', '/usr/lib', '/usr/lib64', '/usr/libexec', '/usr/share',
                 '/bin', '/sbin', '/lib', '/lib64',
                 '/System/Library', '/System/Volumes/Preboot/Cryptexes',
                 '/Library/Frameworks', '/Library/Developer/CommandLineTools',
                 '/Applications/Xcode.app')
RUNTIME_FILES = ('/dev/null', '/dev/urandom', '/Library', '/Library/Developer')


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def _excerpt(text, limit=4000):
    if len(text) <= limit:
        return {'text': text, 'omitted_chars': 0}
    return {'text': text[:limit], 'omitted_chars': len(text) - limit}


def _allowed(name):
    low = name.lower()
    return (not name.startswith('.') and low not in BLOCKED_NAMES
            and not low.startswith('.env') and not low.endswith(BLOCKED_SUFFIXES)
            and 'credential' not in low and 'secret' not in low)


def _probe_failure(result):
    detail = result.stderr.decode('utf-8', 'replace').strip()[:500]
    return f'OS command sandbox probe failed (exit {result.returncode})' + (f': {detail}' if detail else '')


class ToolAdapter:
    """Prepare and execute read, search, list, patch and command proposals."""

    def __init__(self, workspace):
        root = Path(workspace).absolute()
        if not root.is_dir() or root.is_symlink():
            raise ValueError('workspace must be a real directory')
        self.workspace = root
        self._key = os.urandom(32)
        self._lock = threading.RLock()

    def _path(self, name, *, must_exist=True):
        if not isinstance(name, str) or not name or '\x00' in name:
            raise ValueError('invalid workspace path')
        rel = Path(name)
        if rel.is_absolute() or any(part in ('..', '') or not _allowed(part)
                                    for part in rel.parts):
            raise ValueError('path is outside the allowed workspace')
        path = self.workspace / rel
        current = self.workspace
        for part in rel.parts:
            current = current / part
            if current.is_symlink():
                raise ValueError('symlinks are unavailable')
        if must_exist and not path.exists():
            raise ValueError('path does not exist')
        if not must_exist and not path.parent.is_dir():
            raise ValueError('parent directory does not exist')
        return path

    def _files(self):
        total = 0
        for base, dirs, files in os.walk(self.workspace, followlinks=False):
            dirs[:] = sorted(d for d in dirs if _allowed(d) and not (Path(base) / d).is_symlink())
            for name in sorted(files):
                path = Path(base) / name
                if not _allowed(name) or path.is_symlink() or not path.is_file():
                    continue
                size = path.stat().st_size
                total += size
                if size > MAX_FILE or total > MAX_WORKSPACE:
                    raise ValueError('workspace exceeds review size limit')
                yield path

    def _fingerprint(self):
        digest = hashlib.sha256()
        for path in self._files():
            rel = path.relative_to(self.workspace).as_posix()
            digest.update(rel.encode() + b'\0')
            digest.update(str(stat.S_IMODE(path.stat().st_mode)).encode() + b'\0')
            digest.update(self._read_bytes(path))
            digest.update(b'\0')
        return digest.hexdigest()

    def _read_bytes(self, path):
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
        parent = self._parent_fd(path)
        try:
            fd = os.open(path.name, flags, dir_fd=parent)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise ValueError('regular file required')
                chunks = []
                total = 0
                while total <= MAX_FILE:
                    chunk = os.read(fd, min(65536, MAX_FILE + 1 - total))
                    if not chunk: break
                    chunks.append(chunk)
                    total += len(chunk)
                data = b''.join(chunks)
                if len(data) > MAX_FILE:
                    raise ValueError('file exceeds review size limit')
                return data
            finally:
                os.close(fd)
        finally:
            os.close(parent)

    def _parent_fd(self, path):
        rel = path.relative_to(self.workspace)
        flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(self.workspace, flags)
        try:
            for component in rel.parts[:-1]:
                next_fd = os.open(component, flags, dir_fd=fd)
                os.close(fd)
                fd = next_fd
            return fd
        except BaseException:
            os.close(fd)
            raise

    def _text(self, path):
        try:
            return self._read_bytes(path).decode('utf-8')
        except UnicodeDecodeError as exc:
            raise ValueError('UTF-8 text required') from exc

    def _validate(self, tool, args):
        if not isinstance(args, dict):
            raise ValueError('tool arguments must be an object')
        fields = {
            'read': ({'path'}, {'path'}),
            'search': ({'query'}, {'query', 'path'}),
            'list': (set(), {'path'}),
            'patch': ({'path'}, {'path', 'old', 'new', 'content'}),
            'command': ({'argv'}, {'argv', 'timeout'}),
        }
        if tool not in fields:
            raise ValueError('unsupported tool')
        required, allowed = fields[tool]
        if not required <= args.keys() or args.keys() - allowed:
            raise ValueError('invalid tool arguments')
        if tool == 'patch' and (('content' in args) == ('old' in args or 'new' in args)):
            raise ValueError('patch requires content or old and new')
        if tool == 'patch' and 'content' not in args and not {'old', 'new'} <= args.keys():
            raise ValueError('patch requires old and new')
        if tool == 'command':
            argv = args['argv']
            if not isinstance(argv, list) or not argv or any(not isinstance(x, str) or '\x00' in x for x in argv) or not argv[0]:
                raise ValueError('command argv must be nonempty strings')
            name = Path(argv[0]).name.lower()
            if name in BLOCKED_EXECUTABLES or any(Path(x).name.lower() in BLOCKED_EXECUTABLES for x in argv[1:]):
                raise ValueError('controller or agent launch is unavailable')
            if name in {'sh', 'bash', 'zsh', 'fish', 'dash'}:
                raise ValueError('shell launch is unavailable')
            if any(x in ('-m', '-c') and i + 1 < len(argv) and
                   ('harness' in argv[i + 1] or 'codex' in argv[i + 1])
                   for i, x in enumerate(argv)):
                raise ValueError('controller or agent launch is unavailable')
            timeout = args.get('timeout', 15)
            if type(timeout) not in (int, float) or not 0 < timeout <= 120:
                raise ValueError('timeout must be between 0 and 120 seconds')
        elif tool == 'search':
            if not isinstance(args['query'], str) or not args['query'] or len(args['query']) > 200:
                raise ValueError('invalid search query')
        elif tool == 'patch':
            for key in ('old', 'new', 'content'):
                if key in args and (not isinstance(args[key], str) or len(args[key].encode()) > MAX_FILE):
                    raise ValueError('invalid patch text')
            if 'old' in args and not args['old']:
                raise ValueError('old text must be nonempty')

    def prepare(self, tool, args):
        with self._lock:
            try:
                args = json.loads(_json(args))
            except (TypeError, ValueError) as exc:
                raise ValueError('tool arguments must be JSON values') from exc
            self._validate(tool, args)
            fingerprint = self._fingerprint()
            materials = self._materials(tool, args)
            body = {'tool': tool, 'args': args, 'workspace_fingerprint': fingerprint,
                    'materials': materials}
            body['digest'] = hmac.new(self._key, _json(body).encode(), hashlib.sha256).hexdigest()
            return body

    def _materials(self, tool, args):
        if tool == 'command':
            self._sandbox_kind()  # A command cannot be offered without isolation.
            referenced = []
            for value in args['argv'][1:]:
                candidate = value.lstrip('@')
                try:
                    path = self._path(candidate)
                except ValueError:
                    continue
                if path.is_file():
                    referenced.append({'path': candidate, **_excerpt(self._text(path)),
                                       'sha256': hashlib.sha256(self._read_bytes(path)).hexdigest()})
            return {'argv': args['argv'], 'timeout': args.get('timeout', 15),
                    'workspace': str(self.workspace), 'sandbox': sys.platform,
                    'referenced_files': referenced,
                    'writes': 'disposable workspace copy; use patch for durable edits'}
        path = self._path(args.get('path', '.'), must_exist=tool != 'patch' or 'old' in args)
        rel = path.relative_to(self.workspace).as_posix()
        if tool == 'read':
            if not path.is_file(): raise ValueError('file required')
            return {'path': rel, **_excerpt(self._text(path))}
        if tool == 'list':
            if not path.is_dir(): raise ValueError('directory required')
            entries = sorted(p.name + ('/' if p.is_dir() else '') for p in path.iterdir()
                             if _allowed(p.name) and not p.is_symlink())
            return {'path': rel, 'entries': entries[:200], 'omitted_entries': max(0, len(entries)-200)}
        if tool == 'search':
            if not path.is_dir() and not path.is_file(): raise ValueError('file or directory required')
            matches = []
            paths = [path] if path.is_file() else [p for p in self._files() if path == self.workspace or path in p.parents]
            for file in paths:
                try: lines = self._text(file).splitlines()
                except ValueError: continue
                for number, line in enumerate(lines, 1):
                    if args['query'] in line:
                        matches.append({'path': file.relative_to(self.workspace).as_posix(),
                                        'line': number, **_excerpt(line, 300)})
                        if len(matches) >= 100: break
                if len(matches) >= 100: break
            return {'query': args['query'], 'matches': matches,
                    'truncated': len(matches) >= 100}
        if path.exists() and not path.is_file(): raise ValueError('regular file required')
        before = self._text(path) if path.exists() else ''
        if 'content' in args:
            after = args['content']
        else:
            if before.count(args['old']) != 1:
                raise ValueError('old text must occur exactly once')
            after = before.replace(args['old'], args['new'], 1)
        return {'path': rel, 'before': _excerpt(before), 'after': _excerpt(after),
                'before_sha256': hashlib.sha256(before.encode()).hexdigest(),
                'after_sha256': hashlib.sha256(after.encode()).hexdigest()}

    def execute(self, prepared):
        with self._lock:
            if not isinstance(prepared, dict) or 'digest' not in prepared:
                raise ValueError('invalid prepared tool')
            body = {k: v for k, v in prepared.items() if k != 'digest'}
            expected = hmac.new(self._key, _json(body).encode(), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(str(prepared['digest']), expected):
                raise ValueError('prepared tool was changed')
            tool, args = body['tool'], body['args']
            self._validate(tool, args)
            if self._fingerprint() != body['workspace_fingerprint']:
                raise RuntimeError('workspace changed since approval')
            if self._materials(tool, args) != body['materials']:
                raise RuntimeError('tool materials changed since approval')
            if tool == 'patch':
                path = self._path(args['path'], must_exist='old' in args)
                before = self._text(path) if path.exists() else ''
                after = args['content'] if 'content' in args else before.replace(args['old'], args['new'], 1)
                data = after.encode()
                if len(data) > MAX_FILE: raise ValueError('patched file exceeds size limit')
                parent = self._parent_fd(path)
                try:
                    try:
                        old_mode = os.stat(path.name, dir_fd=parent, follow_symlinks=False).st_mode
                    except FileNotFoundError:
                        old_mode = None
                    if old_mode is not None and not stat.S_ISREG(old_mode):
                        raise ValueError('regular file required')
                    mode = stat.S_IMODE(old_mode) if old_mode is not None else 0o644
                    temp = '.managed-' + os.urandom(12).hex()
                    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
                    try:
                        with os.fdopen(fd, 'wb') as stream:
                            stream.write(data)
                            os.fchmod(stream.fileno(), mode)
                        os.replace(temp, path.name, src_dir_fd=parent, dst_dir_fd=parent)
                    finally:
                        try: os.unlink(temp, dir_fd=parent)
                        except FileNotFoundError: pass
                finally:
                    os.close(parent)
                return {'path': args['path'], 'written': len(data)}
            if tool == 'command':
                return self._command(args)
            return body['materials']

    def _sandbox_kind(self):
        if sys.platform == 'darwin' and shutil.which('sandbox-exec'):
            kind = 'macos'
            probe = ['sandbox-exec', '-p', self._mac_profile(), '/usr/bin/true']
        elif sys.platform.startswith('linux') and shutil.which('bwrap'):
            kind = 'linux'
            probe = self._linux_prefix() + ['/usr/bin/true']
        else:
            raise RuntimeError('OS command sandbox is unavailable')
        try:
            result = subprocess.run(probe, stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError('OS command sandbox probe failed') from exc
        if result.returncode:
            raise RuntimeError(_probe_failure(result))
        with tempfile.NamedTemporaryFile(prefix='harness-sandbox-canary-',
                                         dir='/private/tmp' if kind == 'macos' else None) as canary:
            canary.write(b'private canary'); canary.flush()
            os.chmod(canary.name, 0o666)
            denied = probe[:-1] + ['/bin/cat', canary.name]
            try:
                result = subprocess.run(denied, stdin=subprocess.DEVNULL,
                                        capture_output=True, timeout=5)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise RuntimeError('OS command sandbox denial probe failed') from exc
            if result.returncode == 0 or b'private canary' in result.stdout:
                raise RuntimeError('OS command sandbox did not deny outside reads')
        return kind

    def _linux_prefix(self, base=None):
        """Use identical runtime mounts for capability probes and real commands."""
        prefix = ['bwrap', '--unshare-all', '--die-with-parent', '--new-session',
                  '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp']
        for root in RUNTIME_ROOTS:
            if Path(root).exists():
                prefix += ['--ro-bind', root, root]
        if base is not None:
            prefix += ['--bind', str(base), '/managed', '--chdir', '/managed/workspace']
        return prefix + ['--']

    def _mac_profile(self, base=None):
        paths = ' '.join(f'(subpath {_json(p)})' for p in RUNTIME_ROOTS if Path(p).exists())
        files = ' '.join(f'(literal {_json(p)})' for p in RUNTIME_FILES if Path(p).exists())
        if base is not None:
            paths += f' (subpath {_json(str(base))})'
        profile = (f'(version 1)(deny default)(allow process-exec)(allow process-fork)(deny network*)'
                   f'(allow file-read* (literal "/") {paths} {files})')
        if base is not None:
            profile += f'(allow file-write* (subpath {_json(str(base))}))'
        return profile

    def _copy_workspace(self, target):
        for path in self._files():
            dest = target / path.relative_to(self.workspace)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(self._read_bytes(path))
            dest.chmod(0o644)

    def _command(self, args):
        kind = self._sandbox_kind()
        argv = args['argv']
        executable = shutil.which(argv[0], path='/usr/bin:/bin') if '/' not in argv[0] else argv[0]
        if not executable:
            raise ValueError('command executable not found')
        executable = str(Path(executable).resolve())
        if not any(executable == root or executable.startswith(root + '/') for root in RUNTIME_ROOTS):
            raise ValueError('command executable is outside system runtime')
        with tempfile.TemporaryDirectory(prefix='harness-tool-', dir='/private/tmp' if kind == 'macos' else None) as tmp:
            base = Path(tmp)
            work = base / 'workspace'; work.mkdir()
            home = base / 'home'; home.mkdir()
            self._copy_workspace(work)
            env = {'PATH': '/usr/bin:/bin', 'HOME': str(home),
                   'TMPDIR': str(base), 'TMP': str(base), 'TEMP': str(base),
                   'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1'}
            if kind == 'macos':
                if Path('/Library/Developer/CommandLineTools').is_dir():
                    env['DEVELOPER_DIR'] = '/Library/Developer/CommandLineTools'
                profile = self._mac_profile(base)
                prefix = ['sandbox-exec', '-p', profile]
                run_argv = prefix + [executable] + argv[1:]
                cwd = work
            else:
                prefix = self._linux_prefix(base)
                run_argv = prefix + [executable] + argv[1:]
                env['HOME'] = '/managed/home'; env['TMPDIR'] = '/tmp'; env['TMP'] = '/tmp'; env['TEMP'] = '/tmp'
                cwd = work
            # A successful no-op proves the sandbox can start on this host.
            try:
                probe = subprocess.run(prefix + (['/usr/bin/true'] if kind == 'macos' else ['/usr/bin/true']),
                                       cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                       capture_output=True, timeout=5)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise RuntimeError('OS command sandbox probe failed') from exc
            if probe.returncode:
                raise RuntimeError(_probe_failure(probe))
            return self._run_command(run_argv, cwd, env, args.get('timeout', 15), base)

    def _run_command(self, argv, cwd, env, timeout, base):
        """Bound output bytes and kill the whole process group on timeout."""
        process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   close_fds=True, start_new_session=True)
        captured = {'stdout': bytearray(), 'stderr': bytearray()}
        totals = {'stdout': 0, 'stderr': 0}
        selector = selectors.DefaultSelector()
        for label, stream in (('stdout', process.stdout), ('stderr', process.stderr)):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, label)

        def drain(wait):
            for key, _ in selector.select(wait):
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                    key.fileobj.close()
                    continue
                label = key.data
                totals[label] += len(chunk)
                room = MAX_OUTPUT - len(captured[label])
                if room > 0:
                    captured[label].extend(chunk[:room])

        deadline = time.monotonic() + timeout
        timed_out = False
        try:
            while process.poll() is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                drain(min(.1, remaining))
        finally:
            # A command may have left children behind even after its leader exits.
            try: os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError: pass
            process.wait()
            flush_until = time.monotonic() + .5
            while selector.get_map() and time.monotonic() < flush_until:
                drain(.05)
            for key in list(selector.get_map().values()):
                selector.unregister(key.fileobj)
                key.fileobj.close()
            selector.close()

        def output(label):
            return {'text': captured[label].decode('utf-8', 'replace'),
                    'omitted_bytes': max(0, totals[label] - len(captured[label]))}

        return {'exit_code': None if timed_out else process.returncode, 'timed_out': timed_out,
                'stdout': output('stdout'), 'stderr': output('stderr'),
                'writes': 'discarded with disposable workspace copy'}
