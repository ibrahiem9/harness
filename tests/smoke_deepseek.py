# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6,<7", "tomlkit>=0.12,<1"]
# ///
"""Opt-in live test. Uses the local key without displaying it; all work is disposable."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'bin'))
# The executable has no .py suffix, so load its helpers without running main.
import runpy
harness = runpy.run_path(str(ROOT / 'bin/harness'), run_name='harness_smoke')


def main():
    key = harness['load_secrets']().get('DEEPSEEK_API_KEY')
    if not key:
        raise SystemExit('DEEPSEEK_API_KEY is not configured')
    request = urllib.request.Request('https://api.deepseek.com/responses', data=json.dumps({'model': 'deepseek-flash', 'input': 'Reply with exactly SMOKE_OK.', 'reasoning': {'effort': 'high'}, 'max_output_tokens': 256, 'stream': True}).encode(), headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
    events = []
    with urllib.request.urlopen(request, timeout=60) as response:
        for line in response:
            if line.startswith(b'event: '): events.append(line[7:].decode().strip())
    assert 'response.output_text.delta' in events and 'response.completed' in events, events
    print('PASS: direct Responses streaming', flush=True)
    with tempfile.TemporaryDirectory(prefix='harness-deepseek-live-') as tmp:
        base = Path(tmp).resolve()
        project = base / 'project'; project.mkdir()
        (project / 'input.txt').write_text('harness-live-input\n')
        env = dict(os.environ)
        for name in ('HARNESS_HOME', 'HARNESS_DATA_DIR', 'HARNESS_CONFIG_DIR', 'HARNESS_PROFILE'):
            env.pop(name, None)
        env.update(HARNESS_USER_HOME=str(base / 'user'), CODEX_HOME=str(base / 'user/.codex'), DEEPSEEK_API_KEY=key, HARNESS_PROFILE='deepseek')
        install = subprocess.run([sys.executable, str(ROOT / 'bin/harness'), 'install', 'codex'], env=env, capture_output=True, text=True)
        assert install.returncode == 0, install.stderr
        common = [sys.executable, str(ROOT / 'bin/harness'), 'launch', 'codex', '--', '--strict-config', '-c', 'features.hooks=false', '-c', 'features.shell_snapshot=false', '-c', 'features.apps=false', '-c', 'features.multi_agent=false']
        prompt = 'This is a disposable smoke test. Use a shell tool to read input.txt. Then use apply_patch to create result.txt containing exactly harness-live-input on one line and first-turn on the next line. Do not inspect environment variables or access the network. Reply DONE.'
        first = subprocess.run([*common, 'exec', '--skip-git-repo-check', '--sandbox', 'workspace-write', '--json', prompt], cwd=project, env=env, capture_output=True, text=True, timeout=180)
        if first.returncode:
            raise RuntimeError('First Codex turn failed: ' + first.stderr[-3000:])
        items = [json.loads(line) for line in first.stdout.splitlines() if line.startswith('{')]
        assert (project / 'result.txt').read_text() == 'harness-live-input\nfirst-turn\n', first.stdout[-2000:]
        types = {x.get('item', {}).get('type') for x in items}
        assert 'command_execution' in types, types
        assert 'file_change' in types, types
        print('PASS: Codex profile/catalog, shell tool, file edit', flush=True)
        thread = next(x['thread_id'] for x in items if x.get('type') == 'thread.started')
        second = subprocess.run([*common, 'exec', 'resume', thread, '--skip-git-repo-check', '--json', 'Continue the smoke test. Use apply_patch to append exactly follow-up as a third line in result.txt. Preserve the existing lines. Reply DONE.'], cwd=project, env=env, capture_output=True, text=True, timeout=180)
        if second.returncode:
            raise RuntimeError('Follow-up Codex turn failed: ' + second.stderr[-3000:])
        assert (project / 'result.txt').read_text() == 'harness-live-input\nfirst-turn\nfollow-up\n', second.stdout[-2000:]
        print('PASS: resumed follow-up turn', flush=True)


if __name__ == '__main__':
    main()
