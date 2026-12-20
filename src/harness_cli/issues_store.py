"""Portable issue graphs and private, transactional state; no provider imports."""
from __future__ import annotations

from contextlib import contextmanager
import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import time
import uuid

SCHEMA = 1
ISSUE_STATES = {'ready', 'running', 'verifying', 'done', 'blocked', 'failed', 'cancelled'}
RUN_STATES = {'ready', 'running', 'paused', 'cancelled', 'awaiting_final_review', 'complete'}
ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def screen(value):
    """Reject recognizable or environment-known credentials without echoing them."""
    text = json.dumps(value, ensure_ascii=False)
    secrets = [v for k, v in os.environ.items() if k.endswith(('_API_KEY', '_TOKEN', '_SECRET', '_PASSWORD'))]
    if (any(len(v) >= 8 and v in text for v in secrets)
            or re.search(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|\b(?:sk-|ghp_|github_pat_)[A-Za-z0-9_-]{20,}|Bearer\s+\S+|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', text)):
        raise ValueError('credential-like material withheld; remove it before continuing')
    return value


def git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    result = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-C', str(repo), *args], env=env, text=True,
                            capture_output=True, timeout=30)
    if result.returncode:
        raise ValueError('git: ' + result.stderr.strip())
    return result.stdout if '-z' in args else result.stdout.rstrip('\n')


def repository(repo):
    root = Path(git(repo, 'rev-parse', '--show-toplevel')).resolve()
    common = Path(git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir')).resolve()
    return {'id': digest(str(common)), 'common_dir': str(common), 'source': str(root)}


def reference(root, name):
    if not isinstance(name, str) or not name or Path(name).is_absolute():
        raise ValueError('references must be relative project paths')
    root = Path(root).resolve()
    path = root / name
    if '..' in Path(name).parts or any(p.is_symlink() for p in [path, *path.parents] if p.is_relative_to(root)):
        raise ValueError('reference traversal or symlink')
    if not path.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError('cross-project reference')
    if any(part in {'.git', '.env', 'auth.json', 'credentials.json', 'secrets.env'} for part in Path(name).parts):
        raise ValueError('credential/configuration reference forbidden')
    return path


def read_context(path):
    if not path.is_file() or path.stat().st_size > 60000:
        raise ValueError('context reference missing or exceeds 60000-byte boundary')
    return path.read_text()


def strings(value, label, nonempty=True):
    if not isinstance(value, list) or (nonempty and not value) or any(not isinstance(x, str) or not x.strip() for x in value):
        raise ValueError(label + ' must be a list of nonempty strings')


def validate(graph, root=None):
    if not isinstance(graph, dict) or type(graph.get('schema')) is not int or graph['schema'] != SCHEMA:
        raise ValueError('incompatible issue schema')
    if not isinstance(graph.get('brief'), str):
        raise ValueError('brief reference required')
    if root:
        if not read_context(reference(root, graph['brief'])).strip():
            raise ValueError('brief is empty')
    else:
        reference(Path.cwd(), graph['brief'])
    issues = graph.get('issues')
    if not isinstance(issues, list) or not issues or len(issues) > 100:
        raise ValueError('issues must contain 1 to 100 definitions')
    ids = set()
    for item in issues:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not ID.fullmatch(item['id']):
            raise ValueError('invalid stable issue ID')
        if item['id'] in ids:
            raise ValueError('duplicate issue ID')
        ids.add(item['id'])
        for field in ('title', 'rationale'):
            if not isinstance(item.get(field), str) or not item[field].strip():
                raise ValueError(field + ' required')
        for field in ('acceptance', 'scope'):
            strings(item.get(field), field)
        strings(item.get('dependencies'), 'dependencies', False)
        strings(item.get('context', []), 'context', False)
        for scope in item['scope']:
            if scope != '.':
                reference(root or Path.cwd(), scope)
        for ref in item.get('context', []):
            path = reference(root or Path.cwd(), ref)
            if root:
                read_context(path)
        checks = item.get('verification')
        if not isinstance(checks, list) or not checks:
            raise ValueError('required executable verification missing')
        for command in checks:
            strings(command, 'verification argv')
    by_id = {item['id']: item for item in issues}
    visiting, visited = set(), set()
    def visit(key):
        if key not in ids:
            raise ValueError('missing dependency: ' + key)
        if key in visiting:
            raise ValueError('dependency cycle')
        if key in visited:
            return
        visiting.add(key)
        for dep in by_id[key]['dependencies']:
            visit(dep)
        visiting.remove(key)
        visited.add(key)
    for key in ids:
        visit(key)
    return copy.deepcopy(graph)


def load_definition(path, root):
    path = Path(path)
    if path.is_symlink():
        raise ValueError('definition symlink')
    path = path.absolute()
    canonical_root = Path(root).resolve()
    if not path.resolve().is_relative_to(canonical_root):
        raise ValueError('definitions must belong to target project')
    for component in (path, *path.parents):
        if component.resolve() == canonical_root:
            break
        if component.is_symlink():
            raise ValueError('definition path symlink')
    path = path.resolve()
    if path.stat().st_size > 1_000_000:
        raise ValueError('issue definition exceeds 1MB boundary')
    graph = validate(json.loads(path.read_text()), root)
    return graph, digest(graph), hashlib.sha256(reference(root, graph['brief']).read_bytes()).hexdigest()


class IssueStore:
    """One JSON snapshot per run in a separate SQLite database, with atomic edits."""
    def __init__(self, root, readonly=False):
        self.readonly = readonly
        candidate = Path(root).expanduser().absolute()
        self.root = candidate.parent.resolve() / candidate.name
        if self.root.is_symlink():
            raise ValueError('state symlink')
        if not readonly:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not self.root.is_dir() or self.root.stat().st_uid != os.getuid():
            raise ValueError('state directory unavailable or not owned by current user')
        if not readonly:
            self.root.chmod(0o700)
        self.path = self.root / 'issues.sqlite3'
        if self.path.is_symlink():
            raise ValueError('database symlink')
        if readonly:
            self._secure_database(False)
            return
        with self.connection() as db:
            db.execute('CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, body TEXT NOT NULL)')
        self.path.chmod(0o600)

    def _secure_database(self, write):
        if self.root.is_symlink() or not self.root.is_dir() or self.root.stat().st_uid != os.getuid():
            raise ValueError('unsafe state directory')
        flags = (os.O_RDWR | os.O_CREAT) if write else os.O_RDONLY
        fd = os.open(self.path, flags | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        try:
            details = os.fstat(fd)
            if not stat.S_ISREG(details.st_mode) or details.st_uid != os.getuid() or details.st_nlink != 1:
                raise ValueError('database must be an owned private regular file')
            if write:
                os.fchmod(fd, 0o600)
        finally:
            os.close(fd)

    @contextmanager
    def connection(self, write=True):
        if write and self.readonly:
            raise ValueError('read-only store')
        self._secure_database(write)
        db = sqlite3.connect(self.path if write else self.path.as_uri() + '?mode=ro',
                             timeout=10, isolation_level=None, uri=not write)
        try:
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def create(self, repo, definition, authorization):
        identity = repository(repo)
        graph, revision, brief_revision = load_definition(definition, identity['source'])
        screen(graph)
        inputs = {}
        names = {graph['brief'], 'AGENTS.md', 'CLAUDE.md'}
        names.update(ref for issue in graph['issues'] for ref in issue.get('context', []))
        names.update(name for name in git(repo, 'ls-files', '-z', '--cached', '--others', '--exclude-standard').split('\0') if Path(name).name == 'AGENTS.md')
        for name in names:
            path = reference(identity['source'], name)
            if path.is_file():
                content = read_context(path)
                inputs[name] = {'content': content, 'sha256': hashlib.sha256(content.encode()).hexdigest()}
        screen(inputs)
        auth = copy.deepcopy(authorization)
        from .issues_adapters import selection
        auth['worker'] = selection(auth)
        if auth.get('subscription_only') is not True or auth.get('github_publish', False):
            raise ValueError('subscription-only local authorization required')
        if auth.get('sandbox') not in {'workspace-write', 'read-only'}:
            raise ValueError('unsupported permission mode')
        if not isinstance(auth.get('model'), str) or not auth['model'].strip():
            raise ValueError('explicit model required')
        for name in ('max_attempts', 'max_issues', 'worker_timeout', 'verification_timeout', 'run_timeout'):
            if type(auth.get(name)) is not int or auth[name] <= 0:
                raise ValueError('positive limit required: ' + name)
        auth['scopes'] = sorted({scope for issue in graph['issues'] for scope in issue['scope']})
        if len(graph['issues']) > auth['max_issues']:
            raise ValueError('initial graph exceeds max_issues')
        run_id = uuid.uuid4().hex
        run = {'schema': SCHEMA, 'id': run_id, 'project': identity, 'definition': str(Path(definition).resolve()),
               'graph': graph, 'graph_revision': revision, 'brief_revision': brief_revision,
               'inputs': inputs, 'control_version': 0, 'authorization': auth, 'status': 'ready', 'reason': None, 'created_at': time.time(),
               'updated_at': time.time(), 'worktree': None, 'base': git(repo, 'rev-parse', 'HEAD'),
               'issues': {i['id']: {'status': 'blocked' if i['dependencies'] else 'ready',
                          'revision': digest(i), 'attempts': [], 'result': None} for i in graph['issues']},
               'followups': [], 'events': []}
        with self.connection() as db:
            db.execute('INSERT INTO runs VALUES (?,?)', (run_id, json.dumps(run)))
        return run

    def get(self, run_id):
        with self.connection(False) as db:
            row = db.execute('SELECT body FROM runs WHERE id=?', (run_id,)).fetchone()
        if row is None:
            raise ValueError('unknown issue run')
        run = json.loads(row[0])
        if run['schema'] != SCHEMA:
            raise ValueError('incompatible runtime schema')
        return run

    def edit(self, run_id, change):
        with self.connection() as db:
            row = db.execute('SELECT body FROM runs WHERE id=?', (run_id,)).fetchone()
            if row is None:
                raise ValueError('unknown issue run')
            run = json.loads(row[0])
            auth = copy.deepcopy(run['authorization'])
            change(run)
            if run['authorization'] != auth:
                raise ValueError('run authorization is immutable')
            if run['status'] not in RUN_STATES or any(i['status'] not in ISSUE_STATES for i in run['issues'].values()):
                raise ValueError('invalid state')
            screen(run)
            run['updated_at'] = time.time()
            db.execute('UPDATE runs SET body=? WHERE id=?', (json.dumps(run), run_id))
        return run

    @contextmanager
    def lock(self, key):
        if not ID.fullmatch(key):
            raise ValueError('invalid lock key')
        path = self.root / (key + '.lock')
        fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError('another controller owns this project/run') from error
            yield
        finally:
            os.close(fd)
