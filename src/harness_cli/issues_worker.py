"""Native, subscription-only Codex issue sessions, separate from managed workers.

Codex owns its credential store. Harness inspects account/configuration through the
same child which will perform inference; credential files never enter context.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from urllib.parse import unquote, urlsplit

from .codex_protocol import _Protocol
# Compatibility exports for existing native-worker callers.
from .issues_contract import (
    MAX_CONTEXT, MAX_RESULT, STRINGS, ISSUE_FIELDS, RESULT_SCHEMA,
    IssueWorkerError, _safe_text, validate_result,
)

FEATURES = ('apps', 'plugins', 'multi_agent', 'code_mode', 'browser_use',
            'computer_use', 'hooks', 'goals', 'remote_control', 'remote_plugin', 'memories',
            'multi_agent_v2', 'code_mode_only', 'shell_snapshot',
            'skill_mcp_dependency_install', 'skill_search', 'unbounded_connection_retries',
            'image_generation', 'in_app_browser', 'in_app_chat', 'in_app_local_automation',
            'in_app_voice', 'in_app_dictation', 'in_app_updates', 'enable_mcp_apps',
            'codex_apps_mcp_2026_07_28', 'plugin_discovery_prefetch', 'plugin_sharing',
            'recommended_plugins', 'agent_message_board', 'runtime_agent_instances',
            'multi_agent_v2_dynamic_tools', 'external_agent_memory_import',
            'subagent_thread_environments', 'guardian_approval')
OFFICIAL_CHATGPT = {'https://chatgpt.com/backend-api', 'https://chatgpt.com/backend-api/'}
def _without_nulls(value):
    if isinstance(value, dict):
        return {key: _without_nulls(item) for key, item in value.items() if item is not None}
    return value


def _toml(value):
    if isinstance(value, dict):
        return '{' + ', '.join(json.dumps(k) + ' = ' + _toml(v) for k, v in value.items()) + '}'
    if isinstance(value, list):
        return '[' + ', '.join(_toml(item) for item in value) + ']'
    return json.dumps(value)


def _error_category(error):
    value = str(error).lower()
    if any(word in value for word in ('usagelimit', 'ratelimit', 'usage limit', 'rate limit', 'quota', '429', 'sessionbudget')):
        return 'quota'
    if any(word in value for word in ('unauthorized', 'authentication', '401', 'token expired', 'not logged')):
        return 'auth'
    return 'failed'


class NativeIssueWorker:
    def __init__(self, binary=None):
        self.binary = binary or shutil.which('codex')
        self._process = None
        self._lock = threading.Lock()
        self._cancelled = threading.Event()
        self.lifecycle = []
        self.on_event = None
        self._active_rpc = None
        self._active_thread = None
        self._active_turn = None
        self.version = None
        self.profile = 'harness-issue-' + uuid.uuid4().hex

    @staticmethod
    def _environment():
        # Normal HOME/CODEX_HOME retains OS credential-store identity. API/provider
        # overrides and paid-provider secrets are deliberately not inherited.
        allowed = {'PATH', 'HOME', 'USER', 'LOGNAME', 'TMPDIR', 'LANG', 'CODEX_HOME'}
        return {key: value for key, value in os.environ.items()
                if key in allowed or key.startswith('LC_')}

    def _capabilities(self):
        if not self.binary:
            raise IssueWorkerError('unsupported', 'Codex executable is unavailable')
        env = self._environment()
        try:
            version = subprocess.run([self.binary, '--version'], capture_output=True,
                                     text=True, timeout=5, env=env, check=True).stdout.strip()
            with tempfile.TemporaryDirectory(prefix='harness-issue-schema-') as directory:
                result = subprocess.run([self.binary, 'app-server', 'generate-json-schema',
                                         '--experimental', '--out', directory],
                                        env=env, capture_output=True, timeout=15)
                if result.returncode:
                    raise ValueError('schema generation failed')
                root = Path(directory)
                expected = {
                    'ThreadStartParams': {'cwd', 'model', 'modelProvider', 'sandbox', 'approvalPolicy',
                                          'allowProviderModelFallback', 'runtimeWorkspaceRoots', 'permissions', 'environments'},
                    'ThreadStartResponse': {'model', 'modelProvider', 'cwd', 'approvalPolicy', 'sandbox', 'activePermissionProfile', 'runtimeWorkspaceRoots'},
                    'TurnStartParams': {'threadId', 'input', 'outputSchema', 'sandboxPolicy', 'environments'},
                    'EnvironmentStatusParams': {'environmentId'},
                    'EnvironmentInfoResponse': {'cwd', 'shell'},
                    'CommandExecParams': {'command', 'cwd', 'permissionProfile', 'timeoutMs', 'outputBytesCap'},
                    'ThreadResumeParams': {'threadId', 'modelProvider', 'permissions'},
                    'ConfigReadParams': {'cwd'}, 'GetAccountResponse': {'account', 'requiresOpenaiAuth'},
                }
                for name, fields in expected.items():
                    paths = list(root.rglob(name + '.json'))
                    if not paths or not fields <= json.loads(paths[0].read_text()).get('properties', {}).keys():
                        raise ValueError('missing protocol capability: ' + name)
            self.version = version
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
            raise IssueWorkerError('unsupported', 'Installed Codex does not expose the required native issue protocol') from error

    def _open(self, worktree, overrides):
        argv = [self.binary, 'app-server', '--listen', 'stdio://', '--strict-config']
        for key, value in overrides.items():
            argv.extend(['-c', key + '=' + _toml(value)])
        try:
            process = subprocess.Popen(argv, cwd=worktree, env=self._environment(),
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, text=True, bufsize=1,
                                       start_new_session=True)
        except OSError as error:
            raise IssueWorkerError('unsupported', 'Unable to start native Codex app-server') from error
        with self._lock:
            self._process = process
        rpc = _Protocol(process)
        rpc.request('initialize', {'clientInfo': {'name': 'harness-issues', 'version': '1'},
                                  'capabilities': {'experimentalApi': True}}, timeout=15)
        rpc.notify('initialized', {})
        return rpc

    def _close(self):
        with self._lock:
            process, self._process = self._process, None
            rpc, tid, turn = self._active_rpc, self._active_thread, self._active_turn
            self._active_rpc = self._active_thread = self._active_turn = None
        if process is None:
            return
        if rpc is not None and tid is not None and turn is not None:
            try:
                rpc.request('turn/interrupt', {'threadId': tid, 'turnId': turn}, timeout=1)
            except Exception:
                pass
        # Native command descendants belong to this process group as well.
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except OSError:
            pass
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass
            process.wait(timeout=3)
        for pipe in (process.stdin, process.stdout):
            if pipe:
                pipe.close()

    def cancel(self):
        self._cancelled.set()
        self._close()

    @staticmethod
    def _read_config(rpc, worktree):
        result = rpc.request('config/read', {'cwd': str(worktree), 'includeLayers': False})
        if not isinstance(result, dict) or not isinstance(result.get('config'), dict):
            raise IssueWorkerError('unsupported', 'Codex effective configuration is unavailable')
        return result['config']

    @staticmethod
    def _validate_provider(config):
        if config.get('model_provider') not in (None, 'openai'):
            raise IssueWorkerError('auth', 'Subscription-only issues require the native OpenAI provider')
        if config.get('chatgpt_base_url') not in (None, *OFFICIAL_CHATGPT):
            raise IssueWorkerError('auth', 'Custom ChatGPT endpoints are refused in subscription-only mode')
        providers = config.get('model_providers') or {}
        native = providers.get('openai', {})
        if not isinstance(native, dict):
            raise IssueWorkerError('auth', 'Unable to validate effective native OpenAI provider')
        if (native.get('base_url') not in (None, 'https://api.openai.com/v1', 'https://api.openai.com/v1/')
                or any(native.get(key) for key in ('env_key', 'experimental_bearer_token', 'http_headers', 'env_http_headers'))
                or native.get('requires_openai_auth') is False):
            raise IssueWorkerError('auth', 'Custom provider endpoints or credentials are refused in subscription-only mode')
        if config.get('model_catalog_json'):
            raise IssueWorkerError('unsupported', 'Custom model catalogs are refused for native issue workers')

    @staticmethod
    def _account(rpc):
        account = rpc.request('account/read', {'refreshToken': False})
        if ((account.get('account') or {}).get('type') != 'chatgpt'
                or account.get('requiresOpenaiAuth') is not True):
            raise IssueWorkerError('auth', 'ChatGPT-authenticated Codex is required; use codex login')

    @staticmethod
    def _runtime_environment():
        values = {'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONNOUSERSITE': '1',
                  'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_SYSTEM': '/dev/null',
                  'GIT_CONFIG_NOSYSTEM': '1', 'GIT_TERMINAL_PROMPT': '0',
                  'PATH': '/usr/bin:/bin'}
        # Apple's /usr/bin shims invoke xcrun and may write caches outside the
        # issue worktree. Select the actual installed tools, without loading
        # personal Git configuration or granting broad temporary-directory access.
        developer = Path('/Library/Developer/CommandLineTools')
        if os.uname().sysname == 'Darwin' and (developer / 'usr/bin/git').is_file():
            values['PATH'] = str(developer / 'usr/bin') + ':' + values['PATH']
            values['DEVELOPER_DIR'] = str(developer)
        return values

    @staticmethod
    def _integrations(config):
        overrides = {}
        for table in ('mcp_servers', 'plugins'):
            value = config.get(table) or {}
            if not isinstance(value, dict):
                raise IssueWorkerError('unsupported', 'Unable to validate configured integrations')
            overrides[table] = {name: {'enabled': False} for name in value}
        policy = config.get('shell_environment_policy') or {}
        values = policy.get('set') or {}
        if not isinstance(values, dict):
            raise IssueWorkerError('unsupported', 'Unable to validate shell environment overrides')
        overrides['shell_environment_policy.set'] = {name: '' for name in values}
        overrides['shell_environment_policy.set'].update(NativeIssueWorker._runtime_environment())
        return overrides

    @staticmethod
    def _validate_integrations(config):
        for table in ('mcp_servers', 'plugins'):
            for value in (config.get(table) or {}).values():
                if not isinstance(value, dict) or value.get('enabled') is not False:
                    raise IssueWorkerError('unsupported', 'External integrations remain enabled; issue worker refused')
        policy = config.get('shell_environment_policy') or {}
        expected = NativeIssueWorker._runtime_environment()
        if (policy.get('inherit') != 'none'
                or any(value and expected.get(key) != value for key, value in (policy.get('set') or {}).items())
                or any((policy.get('set') or {}).get(key) != value for key, value in expected.items())):
            raise IssueWorkerError('unsupported', 'Ambient shell environment overrides remain enabled')
        features = config.get('features') or {}
        if features.get('code_mode_host') is not True:
            raise IssueWorkerError('unsupported', 'Native repository execution host is unavailable')
        if features.get('skip_host_skill_discovery') is not True:
            raise IssueWorkerError('unsupported', 'Ambient host skill discovery is still enabled')
        if any(features.get(key) is not False for key in FEATURES):
            raise IssueWorkerError('unsupported', 'Codex did not disable all external/delegated capabilities')

    def _prepare(self, worktree, model, sandbox):
        if sandbox not in {'read-only', 'workspace-write'} or not isinstance(model, str) or not model.strip():
            raise IssueWorkerError('unsupported', 'Explicit model and supported sandbox permission mode are required')
        self._capabilities()
        overrides = {'features.' + key: False for key in FEATURES}
        overrides.update({'web_search': 'disabled', 'approvals_reviewer': 'user',
                          'shell_environment_policy.inherit': 'none',
                          'shell_environment_policy.ignore_default_excludes': False,
                          'shell_environment_policy.set': {},
                          'features.skip_host_skill_discovery': True, 'features.code_mode_host': True,
                          'model': model})
        # First child only reads config/auth. Do not start a thread (and therefore
        # hooks/MCP/native tools) until named ambient integrations are disabled.
        rpc = self._open(worktree, overrides)
        config = self._read_config(rpc, worktree)
        self._validate_provider(config)
        self._account(rpc)
        overrides.update(self._integrations(config))
        external_skills = self._external_skills(rpc, worktree)
        overrides['skills.config'] = [{'path': path, 'enabled': False} for path in external_skills]
        expected_profile = self._profile(worktree, sandbox)
        overrides.update({'model_provider': 'openai', 'forced_login_method': 'chatgpt',
                          'permissions.' + self.profile: expected_profile, 'default_permissions': self.profile})
        self._close()
        rpc = self._open(worktree, overrides)
        config = self._read_config(rpc, worktree)
        self._validate_provider(config)
        self._validate_integrations(config)
        actual_profile = (config.get('permissions') or {}).get(self.profile)
        if _without_nulls(actual_profile) != expected_profile:
            raise IssueWorkerError('unsupported', 'Codex changed the restricted issue filesystem permission profile')
        self._account(rpc)
        if self._external_skills(rpc, worktree):
            raise IssueWorkerError('unsupported', 'Ambient host skills remain enabled outside the issue worktree')
        self._local_environment(rpc, worktree)
        return rpc, {'codex_version': self.version, 'auth': 'chatgpt', 'provider': 'openai',
                     'model': model, 'sandbox': sandbox, 'external_tools': 'disabled',
                     'filesystem': 'worktree and minimal runtime reads; credential paths denied',
                     'execution_environment': 'local', 'execution_probe': 'passed'}

    @staticmethod
    def _environment_selection(worktree):
        return [{'environmentId': 'local', 'cwd': str(worktree),
                 'runtimeWorkspaceRoots': [str(worktree)]}]

    def _local_environment(self, rpc, worktree):
        status = rpc.request('environment/status', {'environmentId': 'local'}, timeout=10)
        if not isinstance(status, dict) or status.get('status') != 'ready':
            raise IssueWorkerError('unsupported', 'Native local execution environment is not ready; no remote fallback is permitted')
        info = rpc.request('environment/info', {'environmentId': 'local'}, timeout=10)
        location = urlsplit(info.get('cwd') or '')
        if (location.scheme != 'file' or location.netloc not in ('', 'localhost') or not location.path
                or Path(unquote(location.path)).resolve() != worktree):
            raise IssueWorkerError('unsupported', 'Native local environment does not match the authorized worktree')
        # A successful thread/start is insufficient: the native executor must
        # actually run a bounded read-only command using the same permission
        # profile before any model inference may start.
        checked = rpc.request('command/exec', {'command': ['/bin/pwd'], 'cwd': str(worktree),
            'permissionProfile': self.profile, 'timeoutMs': 5000, 'outputBytesCap': 2048,
            'env': self._runtime_environment()}, timeout=10)
        if (not isinstance(checked, dict) or checked.get('exitCode') != 0
                or not isinstance(checked.get('stdout'), str)
                or not Path(checked['stdout'].strip()).is_absolute()
                or Path(checked['stdout'].strip()).resolve() != worktree):
            raise IssueWorkerError('unsupported', 'Native repository execution probe failed; repair the local executor before dispatch')
        probes = [
            ('Git', ['/bin/sh', '-c', 'git rev-parse --is-inside-work-tree && '
                'git --no-optional-locks -c core.fsmonitor=false status --porcelain --untracked-files=no'], 'true'),
            ('Python', ['/bin/sh', '-c', "python3 -B -c \"from pathlib import Path; assert Path('.git').exists(); print('harness-python-ready')\""],
             'harness-python-ready'),
        ]
        for name, command, marker in probes:
            result = rpc.request('command/exec', {'command': command, 'cwd': str(worktree),
                'permissionProfile': self.profile, 'timeoutMs': 5000, 'outputBytesCap': 2048,
                'env': self._runtime_environment()}, timeout=10)
            if (not isinstance(result, dict) or result.get('exitCode') != 0
                    or not isinstance(result.get('stdout'), str)
                    or marker not in result['stdout'].splitlines()):
                raise IssueWorkerError('unsupported', 'Native ' + name + ' repository probe failed under the authorized permission profile')

    @staticmethod
    def _external_skills(rpc, worktree):
        result = rpc.request('skills/list', {'cwds': [str(worktree)], 'forceReload': True})
        if not isinstance(result, dict) or not isinstance(result.get('data'), list):
            raise IssueWorkerError('unsupported', 'Unable to validate ambient skill exposure')
        paths = set()
        for entry in result['data']:
            for skill in entry.get('skills', []):
                path = Path(skill['path']).resolve()
                if skill.get('enabled') and not path.is_relative_to(worktree):
                    paths.add(str(path))
        return sorted(paths)

    def preflight(self, worktree, model, sandbox):
        try:
            _, metadata = self._prepare(Path(worktree).resolve(), model, sandbox)
            return metadata
        except IssueWorkerError:
            raise
        except Exception as error:
            raise IssueWorkerError(_error_category(error), 'Codex subscription preflight failed; inspect local authentication/configuration') from error
        finally:
            self._close()

    @staticmethod
    def _profile(worktree, sandbox):
        profile = {'extends': ':workspace' if sandbox == 'workspace-write' else ':read-only',
                   'filesystem': {'glob_scan_max_depth': 16, ':root': 'deny', ':minimal': 'read', ':tmpdir': 'deny', ':slash_tmp': 'deny',
                       ':workspace_roots': {'.': 'write' if sandbox == 'workspace-write' else 'read',
                           '**/.env*': 'deny', '.env*': 'deny', '**/auth.json': 'deny',
                           '**/credentials.json': 'deny', '**/secrets.env': 'deny'}},
                   'network': {'enabled': False}}
        # Codex 0.166 may return an empty runtimeWorkspaceRoots projection even
        # with a supplied root. Bind the actual grant to the absolute worktree as
        # well, and keep implicit runtime roots read-only.
        profile['filesystem'][str(worktree)] = dict(profile['filesystem'][':workspace_roots'])
        profile['filesystem'][':workspace_roots']['.'] = 'read'
        developer = NativeIssueWorker._runtime_environment().get('DEVELOPER_DIR')
        if developer:
            profile['filesystem'][developer] = 'read'
        # Linked worktrees need read access to common Git objects/refs to inspect
        # current history. Writes remain denied (including commit and branch ops).
        result = subprocess.run(['git', '-C', str(worktree), 'rev-parse', '--path-format=absolute', '--git-common-dir'],
                                text=True, capture_output=True, timeout=10, env=NativeIssueWorker._environment())
        if result.returncode == 0:
            profile['filesystem'][str(Path(result.stdout.strip()).resolve())] = 'read'
        return profile

    def _validate_thread(self, started, worktree, model, sandbox, expected_thread=None):
        thread = started.get('thread') or {}
        ident = thread.get('id')
        policy = started.get('sandbox') or {}
        expected = 'workspaceWrite' if sandbox == 'workspace-write' else 'readOnly'
        active = started.get('activePermissionProfile') or {}
        environments = thread.get('environments')
        if environments != self._environment_selection(worktree):
            raise IssueWorkerError('unsupported', 'Native thread did not select only the authorized local execution environment')
        runtime_roots = started.get('runtimeWorkspaceRoots')
        if not isinstance(runtime_roots, list) or any(Path(root).resolve() != worktree for root in runtime_roots):
            raise IssueWorkerError('unsupported', 'Native thread changed the authorized runtime workspace roots')
        if (not isinstance(ident, str) or not ident or (expected_thread and ident != expected_thread)
                or started.get('modelProvider') != 'openai' or started.get('model') != model
                or Path(started.get('cwd', '/')).resolve() != worktree
                or started.get('approvalPolicy') != 'on-request'
                or started.get('approvalsReviewer') != 'user' or active.get('id') != self.profile
                or policy.get('type') not in ({expected, 'readOnly'} if sandbox == 'workspace-write' else {'readOnly'})
                or policy.get('networkAccess', False) is not False):
            raise IssueWorkerError('unsupported', 'Native thread changed the authorized model, provider, cwd, or permission policy')
        # A granular named write profile projects to legacy readOnly on Codex
        # 0.166.0. The exact effective profile was validated before thread launch;
        # its active identity is authoritative, not this lossy legacy projection.
        if expected == 'workspaceWrite':
            roots = [Path(root).resolve() for root in policy.get('writableRoots', [])]
            if any(root != worktree for root in roots):
                raise IssueWorkerError('unsupported', 'Native thread has writable roots outside the issue worktree')
        return ident

    def _event(self, method, params):
        # Keep bounded lifecycle facts, not prompts, reasoning, command output,
        # RPC error text or credential/account material.
        event = {'event': method, 'at': time.time()}
        item = params.get('item') or {}
        if isinstance(item, dict) and isinstance(item.get('type'), str):
            event['item_type'] = item['type'][:80]
        error = params.get('error') or {}
        code = error.get('codexErrorInfo') if isinstance(error, dict) else None
        if isinstance(code, str) and re.fullmatch(r'[A-Za-z0-9_]{1,80}', code):
            event['failure_code'] = code
        if len(self.lifecycle) < 200:
            self.lifecycle.append(event)
            if self.on_event is not None:
                # Checkpoint failures must stop dispatch; an unrecorded lifecycle
                # transition cannot be treated as successful worker completion.
                self.on_event(dict(event))

    @staticmethod
    def _quota(rpc):
        # Read-only RPC. No reset-credit redemption, upsell, purchase, or provider
        # switch is reachable from this adapter.
        try:
            limits = rpc.request('account/rateLimits/read', {}, timeout=10)
        except (RuntimeError, TimeoutError, ValueError, TypeError) as error:
            raise IssueWorkerError('unsupported', 'Unable to verify included subscription usage; no inference dispatched') from error
        if not isinstance(limits, dict) or limits.get('ordinaryUsageAllowed') is not True:
            raise IssueWorkerError('quota', 'Included subscription usage permission is exhausted or unknown; no inference dispatched')
        buckets = (limits.get('rateLimitsByLimitId') or {}).values()
        if not buckets:
            buckets = [limits.get('rateLimits') or {}]
        resets = []
        for bucket in buckets:
            if bucket.get('rateLimitReachedType') or bucket.get('spendControlReached') is True:
                raise IssueWorkerError('quota', 'Subscription usage limit reached; no automatic retry or credit redemption')
            for field in ('primary', 'secondary'):
                window = bucket.get(field) or {}
                if window.get('usedPercent', 0) >= 100:
                    raise IssueWorkerError('quota', 'Subscription usage limit reached; reset: ' + str(window.get('resetsAt', 'unknown')))
                if window.get('resetsAt') is not None:
                    resets.append(window['resetsAt'])
        return {'reset_at': min(resets) if resets else None, 'available': True}

    def run(self, worktree, model, sandbox, context, timeout, thread_id=None,
            on_thread=lambda value: None, cancelled=lambda: False):
        worktree = Path(worktree).resolve()
        if not isinstance(context, str) or len(context.encode()) > MAX_CONTEXT:
            raise IssueWorkerError('unsupported', 'Issue starting context exceeds bounded allowance')
        if not isinstance(timeout, (float, int)) or isinstance(timeout, bool) or timeout <= 0:
            raise IssueWorkerError('unsupported', 'Positive worker wall-clock limit required')
        self._cancelled.clear()
        self.lifecycle = []
        deadline = time.monotonic() + timeout
        stopped = threading.Event()
        expired = threading.Event()
        def watch():
            while not stopped.wait(.1):
                if time.monotonic() >= deadline:
                    expired.set(); self._close(); continue
                if self._cancelled.is_set() or cancelled():
                    self._cancelled.set(); self._close(); continue
        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        rpc = None
        tid = None
        turn_id = None
        try:
            if cancelled():
                raise IssueWorkerError('cancelled', 'Issue worker cancelled before launch')
            rpc, metadata = self._prepare(worktree, model, sandbox)
            quota = self._quota(rpc)
            params = {'model': model, 'modelProvider': 'openai', 'cwd': str(worktree),
                      'permissions': self.profile, 'approvalPolicy': 'on-request', 'approvalsReviewer': 'user',
                      'runtimeWorkspaceRoots': [str(worktree)],
                      'developerInstructions': 'You are a scoped issue worker. Follow the supplied task and project instructions. '
                          'Use native repository tools only within the authorized worktree. Always set login:false on exec_command '
                          'to preserve the supplied safe runtime PATH and Git configuration. Global skill catalogs and personal '
                          'memory are outside this task; do not attempt to read them. Do not delegate, invoke external providers, '
                          'request extra credits, commit, push, merge, deploy, or broaden permissions.'}
            if thread_id:
                params['threadId'] = thread_id
                started = rpc.request('thread/resume', params, timeout=30)
            else:
                params.update({'ephemeral': False, 'allowProviderModelFallback': False,
                               'environments': self._environment_selection(worktree)})
                started = rpc.request('thread/start', params, timeout=30)
            tid = self._validate_thread(started, worktree, model, sandbox, thread_id)
            # The durable callback must succeed before any inference is allowed.
            on_thread(tid)
            self._event('thread/resumed' if thread_id else 'thread/started', {})
            if expired.is_set() or self._cancelled.is_set() or cancelled():
                raise IssueWorkerError('cancelled', 'Issue worker stopped before inference')
            turn = rpc.request('turn/start', {'threadId': tid, 'input': [
                {'type': 'text', 'text': context + '\nReturn the required JSON issue result. '
                 'Use exact acceptance criterion strings. Never invoke subagents, external providers, '
                 'credit redemption, git commits, merges, push or deployment. Inspect current code first.'}],
                'outputSchema': RESULT_SCHEMA, 'runtimeWorkspaceRoots': [str(worktree)],
                'environments': self._environment_selection(worktree),
                'permissions': self.profile}, timeout=20)
            turn_id = (turn.get('turn') or {}).get('id')
            with self._lock:
                self._active_rpc, self._active_thread, self._active_turn = rpc, tid, turn_id
            final = None
            usage = None
            while time.monotonic() < deadline:
                if self._cancelled.is_set() or cancelled():
                    raise IssueWorkerError('cancelled', 'Issue worker cancelled; inspect worktree before retry')
                try:
                    event = rpc.events.get(timeout=.1)
                except queue.Empty:
                    continue
                if isinstance(event, BaseException):
                    raise event
                method, params = event.get('method', ''), event.get('params') or {}
                # Ignore unrelated threads; one app-server child owns one attempt.
                if params.get('threadId') not in (None, tid):
                    continue
                self._event(method, params)
                if method == 'thread/tokenUsage/updated':
                    reported = params.get('tokenUsage') or {}
                    last = reported.get('last') if isinstance(reported, dict) else None
                    fields = ('inputTokens', 'cachedInputTokens', 'outputTokens',
                              'reasoningOutputTokens', 'totalTokens')
                    if isinstance(last, dict) and all(type(last.get(k)) is int and 0 <= last[k] <= 2**53-1 for k in fields):
                        usage = {'source': 'provider', 'scope': 'last_turn',
                                 **{key: last[key] for key in fields}}
                if 'id' in event:
                    # All interactive grants/input are unresolved authorization,
                    # never an opportunity to broaden native permissions.
                    rpc.respond(event['id'], error={'code': -32601, 'message': 'Harness issue worker requires human intervention'})
                    raise IssueWorkerError('approval', 'Native Codex requested interactive approval/input; resume after resolving scope or permissions')
                if method == 'account/rateLimits/updated':
                    if 'ordinaryUsageAllowed' in params and params['ordinaryUsageAllowed'] is not True:
                        raise IssueWorkerError('quota', 'Included subscription usage permission became unavailable; worker paused')
                    snapshot = params.get('rateLimits') or {}
                    windows = [snapshot.get('primary') or {}, snapshot.get('secondary') or {}]
                    if snapshot.get('rateLimitReachedType') or any(w.get('usedPercent', 0) >= 100 for w in windows):
                        raise IssueWorkerError('quota', 'Subscription usage limit reached during the issue; no automatic retry or credit redemption')
                if method == 'account/updated' and params.get('authMode') != 'chatgpt':
                    raise IssueWorkerError('auth', 'Native Codex authentication changed during the issue')
                if method == 'error':
                    error = params.get('error') or params
                    raise IssueWorkerError(_error_category(error), 'Native Codex reported a failed/interrupted operation; inspect private lifecycle evidence')
                if method == 'item/completed':
                    item = params.get('item') or {}
                    if item.get('type') == 'agentMessage' and item.get('phase') in (None, 'final_answer'):
                        candidate = item.get('text', '')
                        if isinstance(candidate, str) and len(candidate.encode()) <= MAX_RESULT:
                            final = candidate
                if method == 'turn/completed':
                    completed = params.get('turn') or {}
                    if turn_id and completed.get('id') != turn_id:
                        continue
                    if completed.get('status') != 'completed' or completed.get('error'):
                        raise IssueWorkerError(_error_category(completed.get('error')), 'Native Codex turn did not complete successfully')
                    if final is None:
                        for item in completed.get('items', []):
                            if item.get('type') == 'agentMessage' and item.get('phase') in (None, 'final_answer'):
                                final = item.get('text')
                    try:
                        if not isinstance(final, str) or len(final.encode()) > MAX_RESULT:
                            raise ValueError('missing or oversized final message')
                        result = validate_result(json.loads(final))
                    except (ValueError, TypeError) as error:
                        raise IssueWorkerError('failed', 'Native Codex returned no schema-valid final issue result') from error
                    with self._lock:
                        self._active_turn = None
                    result.update({'status': 'completed', 'thread_id': tid, 'lifecycle': self.lifecycle,
                                   'metadata': metadata, 'quota': quota, 'usage': usage})
                    return result
            raise IssueWorkerError('timeout', 'Native issue worker exceeded its wall-clock limit; outcome requires inspection')
        except IssueWorkerError as error:
            error.lifecycle = list(self.lifecycle)
            error.thread_id = tid
            raise
        except BaseException as error:
            if expired.is_set():
                raise IssueWorkerError('timeout', 'Native issue worker exceeded its wall-clock limit; outcome requires inspection') from error
            if self._cancelled.is_set() or cancelled() or isinstance(error, KeyboardInterrupt):
                raise IssueWorkerError('cancelled', 'Native issue worker interrupted; outcome requires inspection') from error
            raise IssueWorkerError(_error_category(error), 'Native Codex session failed; inspect authentication, permissions, and saved worktree') from error
        finally:
            stopped.set()
            self._close()
            watcher.join(timeout=4)
