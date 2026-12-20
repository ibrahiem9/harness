"""Capability-gated Claude Code issue transport.

Claude performs inference with native tools disabled. Repository effects are
bounded read/list/search/patch proposals executed by Harness, never Claude Code
commands. The controller still owns scope, verification, and publication.

The native CLI currently has no verified included-subscription-only usage probe.
Consequently the production preflight refuses inference; fixture transport
coverage is not evidence of live subscription safety or provider compatibility.
See https://code.claude.com/docs/en/cli-reference and /docs/en/headless.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import selectors
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import uuid
import weakref

from .execution_tools import ToolAdapter
from .issues_contract import MAX_CONTEXT, MAX_RESULT, RESULT_SCHEMA, IssueWorkerError, validate_result
from .paths import STATE

MAX_STREAM = 256_000
MAX_STEPS = 40
ACTIONS = ('read', 'list', 'search', 'patch')
PROPOSAL_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'properties': {
        'action': {'type': 'string', 'enum': [*ACTIONS, 'finish']},
        'arguments': {'type': 'object', 'additionalProperties': False,
                      'properties': {key: {'type': 'string'} for key in
                                     ('path', 'query', 'content', 'old', 'new')}},
        'result': {'anyOf': [RESULT_SCHEMA, {'type': 'null'}]},
    },
    'required': ['action', 'arguments', 'result'],
}
SYSTEM_PROMPT = (
    'You are a scoped Harness issue worker. Native tools are disabled. '
    'Inspect code by returning one JSON proposal at a time. Use action read with '
    'arguments {path}; list with {path}; search with {query,path}; patch with '
    '{path,content} to create/replace a UTF-8 file, or {path,old,new} for one exact '
    'replacement. Paths must be relative existing-parent repository paths; '
    'symlinks, hidden files, credential paths and commands are unavailable. '
    'Harness returns the operation result in your next prompt. Only patch '
    'authorized issue paths. Do not delegate, commit, publish or call providers. '
    'Required checks belong to the controller. To finish return action finish, '
    'arguments {}, and result containing summary,decisions,unresolved,followups,'
    'acceptance as specified by the result schema. All other proposals have '
    'result null. Preserve exact acceptance criterion strings. Never report '
    'checks as passed merely because you implemented their expected behavior.'
)


class ClaudeIssueWorker:
    """Native-login adapter, locked until included-usage safety is verifiable."""
    adapter = 'claude'

    def __init__(self, binary=None, session_root=None):
        self.binary = binary or shutil.which('claude')
        candidate = Path(session_root if session_root is not None else STATE / 'issues' / 'claude-sessions').expanduser().absolute()
        self.session_root = candidate.parent.resolve() / candidate.name
        self.version = None
        self.lifecycle = []
        self.on_event = None
        self._process = None
        self._lock = threading.Lock()
        self._cleanup_lock = threading.Lock()
        self._cleaned_processes = weakref.WeakSet()
        self._cancelled = threading.Event()

    @staticmethod
    def _environment():
        # Keep native credential-store identity, never API/provider overrides.
        allowed = {'PATH', 'HOME', 'USER', 'LOGNAME', 'TMPDIR', 'LANG'}
        env = {key: value for key, value in os.environ.items()
               if key in allowed or key.startswith('LC_')}
        env.update({'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1',
                    'CLAUDE_CODE_DISABLE_BACKGROUND_TASKS': '1',
                    'CLAUDE_CODE_DISABLE_FAST_MODE': '1',
                    'CLAUDE_CODE_DISABLE_WORKFLOWS': '1'})
        return env

    def _event(self, name, **fields):
        if len(self.lifecycle) >= 100:
            return
        event = {'event': name, **fields}
        self.lifecycle.append(event)
        if self.on_event:
            self.on_event(event)

    def _terminate(self, process):
        if process is None:
            return
        # cancel() and the I/O thread's finally block can race. Cleanup owns the
        # process group until it has reaped the leader, then records the Popen
        # object (not its reusable PID). Later callers must never signal it.
        with self._cleanup_lock:
            if process in self._cleaned_processes:
                return
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=3)
            self._cleaned_processes.add(process)

    def cancel(self):
        self._cancelled.set()
        with self._lock:
            process = self._process
        self._terminate(process)

    def _check(self, deadline, cancelled):
        if self._cancelled.is_set() or cancelled():
            raise IssueWorkerError('cancelled', 'Claude issue worker cancelled; inspect saved worktree')
        if time.monotonic() >= deadline:
            raise IssueWorkerError('timeout', 'Claude issue worker exceeded its wall-clock limit')

    def _invoke(self, args, cwd, deadline, cancelled, prompt=''):
        self._check(deadline, cancelled)
        with tempfile.TemporaryFile() as source:
            source.write(prompt.encode()); source.seek(0)
            try:
                process = subprocess.Popen([self.binary, *args], cwd=cwd, env=self._environment(),
                                           stdin=source, stdout=subprocess.PIPE,
                                           stderr=subprocess.DEVNULL, start_new_session=True)
            except OSError as error:
                raise IssueWorkerError('unsupported', 'Claude Code executable could not be started') from error
            with self._lock:
                self._process = process
            output = bytearray()
            selector = selectors.DefaultSelector()
            os.set_blocking(process.stdout.fileno(), False)
            selector.register(process.stdout, selectors.EVENT_READ)
            try:
                while selector.get_map() or process.poll() is None:
                    self._check(deadline, cancelled)
                    for key, _ in selector.select(.05):
                        chunk = os.read(key.fileobj.fileno(), 65536)
                        if not chunk:
                            selector.unregister(key.fileobj)
                        else:
                            output.extend(chunk)
                            if len(output) > MAX_STREAM:
                                raise IssueWorkerError('failed', 'Claude Code output exceeds its bounded allowance')
                self._check(deadline, cancelled)
                return process.returncode, output.decode('utf-8', 'strict')
            except UnicodeDecodeError as error:
                raise IssueWorkerError('failed', 'Claude Code returned non-UTF-8 protocol data') from error
            finally:
                self._terminate(process)
                selector.close()
                process.stdout.close()
                with self._lock:
                    if self._process is process:
                        self._process = None

    def _included_usage(self):
        # Native login alone does not prove extra usage is disabled. No direct
        # quota API or credential-file inspection is substituted for that proof.
        raise IssueWorkerError('unsupported', 'Claude Code included-subscription-only usage and managed-policy isolation are not verified; no inference dispatched')

    def _session_directory(self, session, model, worktree, resume):
        """Keep native cwd stable across controller/worker restarts.

        This directory is private control state, never a repository tool root.
        A missing or mismatched resume identity is uncertain work, not permission
        to silently create a fresh conversation with an old session UUID.
        """
        root = self.session_root
        if root == worktree or worktree in root.parents or root.is_symlink():
            raise IssueWorkerError('unsupported', 'Claude session state must be outside the issue worktree')
        expected = {'schema': 1, 'session_id': session, 'model': model, 'worktree': str(worktree)}
        try:
            if not resume:
                root.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not root.is_dir() or root.stat().st_uid != os.getuid():
                raise ValueError('unsafe session root')
            root.chmod(0o700)
            directory = root / session
            if directory.is_symlink():
                raise ValueError('session symlink')
            if not resume:
                directory.mkdir(mode=0o700)
            if (not directory.is_dir() or directory.stat().st_uid != os.getuid()
                    or directory.stat().st_mode & 0o077):
                raise ValueError('unsafe session directory')
            identity = directory / 'session.json'
            flags = os.O_RDONLY if resume else os.O_WRONLY | os.O_CREAT | os.O_EXCL
            fd = os.open(identity, flags | getattr(os, 'O_NOFOLLOW', 0), 0o600)
            with os.fdopen(fd, 'r' if resume else 'w') as stream:
                details = os.fstat(stream.fileno())
                if (not stat.S_ISREG(details.st_mode) or details.st_uid != os.getuid()
                        or details.st_mode & 0o077 or details.st_size > 4096 or details.st_nlink != 1):
                    raise ValueError('unsafe session identity')
                if resume:
                    if json.load(stream) != expected:
                        raise ValueError('session identity changed')
                else:
                    json.dump(expected, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
            return directory
        except (OSError, ValueError, TypeError) as error:
            raise IssueWorkerError('unsupported', 'Claude saved session identity is unavailable or changed; reconcile before retry') from error

    def _preflight(self, cwd, deadline, cancelled):
        if not self.binary:
            raise IssueWorkerError('unsupported', 'Claude Code executable is unavailable')
        code, help_text = self._invoke(['--help'], cwd, deadline, cancelled)
        required = ('--print', '--safe-mode', '--restricted', '--json-schema', '--tools',
                    '--strict-mcp-config', '--setting-sources', '--settings', '--session-id',
                    '--resume', '--disable-slash-commands', '--output-format', '--max-turns')
        if code or any(flag not in help_text for flag in required):
            raise IssueWorkerError('unsupported', 'Installed Claude Code lacks the required isolated issue protocol')
        code, version = self._invoke(['--version'], cwd, deadline, cancelled)
        if code or not version.strip() or len(version) > 200:
            raise IssueWorkerError('unsupported', 'Claude Code version is unavailable')
        self.version = version.strip()
        code, output = self._invoke(['auth', 'status', '--json'], cwd, deadline, cancelled)
        try:
            account = json.loads(output)
        except ValueError:
            account = {}
        if (code or not isinstance(account, dict) or account.get('authMethod') != 'claude.ai'
                or account.get('apiProvider') != 'firstParty'):
            raise IssueWorkerError('auth', 'Native Claude subscription login required; use claude auth login')
        self._event('account_verified', auth='claude.ai', provider='anthropic')
        return self._included_usage()

    @staticmethod
    def _arguments(model, thread_id, resume):
        settings = {'disableAllHooks': True, 'enabledPlugins': {}, 'fallbackModel': [],
                    'fastMode': False, 'autoMemoryEnabled': False}
        return ['--print', '--output-format', 'stream-json', '--verbose', '--safe-mode',
                '--restricted', '--tools', '', '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}',
                '--setting-sources', '', '--settings', json.dumps(settings),
                '--disable-slash-commands', '--model', model, '--max-turns', '3',
                '--json-schema', json.dumps(PROPOSAL_SCHEMA), '--system-prompt', SYSTEM_PROMPT,
                '--resume' if resume else '--session-id', thread_id]

    @staticmethod
    def _response(output, model, thread_id, code):
        try:
            events = [json.loads(line) for line in output.splitlines() if line.strip()]
        except ValueError as error:
            raise IssueWorkerError('failed', 'Claude Code returned malformed protocol data') from error
        if any(not isinstance(event, dict) for event in events):
            raise IssueWorkerError('failed', 'Claude Code returned malformed protocol events')
        results = [event for event in events if event.get('type') == 'result']
        if len(results) != 1:
            raise IssueWorkerError('failed', 'Claude Code did not return one final result')
        result = results[0]
        if code or result.get('is_error') or result.get('subtype') != 'success':
            # Classify only native error records, never ordinary assistant/tool text.
            detail = json.dumps([result.get('errors'), result.get('result')]).lower()
            category = 'quota' if any(s in detail for s in ('rate_limit', 'quota', 'usage limit', 'credit balance', 'hit your limit')) else (
                'auth' if any(s in detail for s in ('authentication', 'unauthorized', 'not logged', '401')) else 'failed')
            raise IssueWorkerError(category, 'Claude Code did not complete successfully; no automatic retry or fallback')
        initial = [event for event in events if event.get('type') == 'system' and event.get('subtype') == 'init']
        if len(initial) != 1:
            raise IssueWorkerError('unsupported', 'Claude Code did not attest its execution configuration')
        init = initial[0]
        if (init.get('model') != model or init.get('session_id') != thread_id
                or result.get('session_id') != thread_id
                or init.get('tools') not in ([], ['StructuredOutput'])
                or init.get('mcp_servers') != []
                or init.get('plugins', []) or init.get('skills', [])):
            raise IssueWorkerError('unsupported', 'Claude Code changed model/session or enabled external capabilities')
        # A transport must not silently use another model after the init event.
        models = result.get('modelUsage', {})
        if not isinstance(models, dict) or any(key != model for key in models):
            raise IssueWorkerError('unsupported', 'Claude Code reported unauthorized model usage')
        value = result.get('structured_output')
        if (not isinstance(value, dict) or set(value) != {'action', 'arguments', 'result'}
                or value['action'] not in (*ACTIONS, 'finish') or not isinstance(value['arguments'], dict)
                or len(json.dumps(value).encode()) > MAX_RESULT):
            raise IssueWorkerError('failed', 'Claude Code returned no bounded schema-valid proposal')
        if value['action'] == 'finish':
            if value['arguments']:
                raise IssueWorkerError('failed', 'Final issue proposal has unexpected tool arguments')
            validate_result(value['result'])
        elif value['result'] is not None:
            raise IssueWorkerError('failed', 'Tool proposal cannot also claim a final result')
        # Only measured token counts are recorded. Missing usage stays unknown.
        measured = result.get('usage')
        usage = None
        if isinstance(measured, dict):
            usage = {key: measured[key] for key in ('input_tokens', 'output_tokens',
                     'cache_read_input_tokens', 'cache_creation_input_tokens')
                     if type(measured.get(key)) is int and measured[key] >= 0}
        return value, usage or None

    def run(self, worktree, model, sandbox, context, timeout, thread_id=None,
            on_thread=lambda value: None, cancelled=lambda: False):
        if (not isinstance(model, str) or not model.strip() or sandbox not in {'read-only', 'workspace-write'}
                or not isinstance(context, str) or len(context.encode()) > MAX_CONTEXT
                or type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0):
            raise IssueWorkerError('unsupported', 'Explicit model, bounded context, sandbox and positive timeout required')
        if thread_id is not None:
            try:
                if str(uuid.UUID(thread_id)) != thread_id:
                    raise ValueError('noncanonical session')
            except (ValueError, TypeError, AttributeError) as error:
                raise IssueWorkerError('unsupported', 'Claude resume requires its exact saved UUID session') from error
        worktree = Path(worktree).resolve()
        tools = ToolAdapter(worktree)
        self._cancelled.clear()
        self.lifecycle = []
        deadline = time.monotonic() + timeout
        usage = {}
        resumed = thread_id is not None
        thread_id = thread_id or str(uuid.uuid4())
        # Preflight has no session side effects. The stable neutral cwd is then
        # created before the durable callback and retained for explicit resume.
        with tempfile.TemporaryDirectory(prefix='harness-issue-claude-') as directory:
            quota = self._preflight(Path(directory), deadline, cancelled)
        self._check(deadline, cancelled)
        cwd = self._session_directory(thread_id, model, worktree, resumed)
        self._check(deadline, cancelled)
        on_thread(thread_id)  # Durable launch intent before any inference.
        self._event('thread/resumed' if resumed else 'thread/started')
        prompt = context
        for _ in range(MAX_STEPS):
            self._check(deadline, cancelled)
            code, output = self._invoke(self._arguments(model, thread_id, resumed), cwd,
                                        deadline, cancelled, prompt)
            value, measured = self._response(output, model, thread_id, code)
            if measured:
                for key, count in measured.items():
                    usage[key] = usage.get(key, 0) + count
            self._event('proposal/received', action=value['action'])
            self._check(deadline, cancelled)
            if value['action'] == 'finish':
                return {**value['result'], 'status': 'completed', 'thread_id': thread_id,
                        'lifecycle': list(self.lifecycle), 'usage': usage or None, 'quota': quota,
                        'metadata': {'adapter': 'claude', 'version': self.version, 'model': model,
                                     'auth': 'claude.ai', 'native_tools': 'disabled',
                                     'repository_tools': list(ACTIONS)}}
            if value['action'] == 'patch' and sandbox == 'read-only':
                raise IssueWorkerError('approval', 'Read-only Claude issue worker proposed a write')
            try:
                prepared = tools.prepare(value['action'], value['arguments'])
                self._check(deadline, cancelled)
                outcome = tools.execute(prepared)
            except (ValueError, OSError, RuntimeError) as error:
                raise IssueWorkerError('failed', 'Claude repository proposal exceeded the bounded tool contract') from error
            self._event('proposal/executed', action=value['action'])
            prompt = json.dumps({'tool_result': outcome})
            if len(prompt.encode()) > MAX_CONTEXT:
                raise IssueWorkerError('failed', 'Repository tool result exceeds context allowance')
            resumed = True
        raise IssueWorkerError('timeout', 'Claude issue worker exhausted its bounded proposal allowance')
