#!/usr/bin/env python3
"""Install a wheel and exercise neutral configuration outside the source checkout."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import tempfile
import venv


def snapshot(root):
    return {
        str(path.relative_to(root)): ("link", os.readlink(path)) if path.is_symlink() else ("file", path.read_bytes())
        for path in root.rglob("*") if path.is_symlink() or path.is_file()
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    args = parser.parse_args()
    wheel = args.wheel.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="harness-wheel-") as temporary:
        root = Path(temporary)
        home, outside, environment = root / "home", root / "outside checkout", root / "venv"
        home.mkdir()
        outside.mkdir()
        venv.EnvBuilder(with_pip=True).create(environment)
        python, harness = environment / "bin/python", environment / "bin/harness"
        env = {key: value for key, value in os.environ.items() if not key.startswith(("HARNESS_", "XDG_", "CLAUDE_", "CODEX_", "CURSOR_", "OPENCODE_", "ANTHROPIC_", "OPENAI_")) and key not in {"PYTHONPATH", "PYTHONHOME"}}
        env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
                   XDG_STATE_HOME=str(home / ".local/state"), XDG_CACHE_HOME=str(home / ".cache"),
                   XDG_DATA_HOME=str(home / ".local/share"),
                   PATH=str(environment / "bin") + os.pathsep + env.get("PATH", ""),
                   PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
        subprocess.run([str(python), "-m", "pip", "install", str(wheel)], cwd=outside, env=env, check=True)

        def run(*words):
            print("Smoke:", " ".join(words), flush=True)
            return subprocess.run([str(harness), *words], cwd=outside, env=env, check=True)

        run("--help")
        run("issues", "--help")
        run("issues", "plan", "--help")
        run("issues", "run", "--help")
        run("issues", "resume", "--help")
        run("issues", "adapters")
        subprocess.run([str(python), "-c",
            "import sys; import harness_cli.issues, harness_cli.issues_planning, harness_cli.issues_worker, harness_cli.issues_claude, harness_cli.issues_contract"],
            cwd=outside, env=env, check=True)
        run("launch", "--help")
        run("init")
        initialized = snapshot(home)
        run("init")
        assert snapshot(home) == initialized, "Repeated init changed existing configuration"
        run("build")
        built = snapshot(home)
        run("build", "--check")
        assert snapshot(home) == built, "build --check mutated user files"
        for cli in ("claude", "codex", "cursor", "opencode"):
            run("install", cli, "--dry-run")
            assert snapshot(home) == built, f"install {cli} --dry-run mutated user files"
        run("uninstall", "all", "--dry-run")
        run("chat", "codex", "--dry-run")
        run("chat", "deepseek", "--dry-run")
        run("memory-path", "--cwd", str(outside))
        run("lessons-path")
        run("shell", "bash")
        run("shell", "zsh")
        assert snapshot(home) == built, "A preview command mutated user files"
        for helper in ("handoff", "memsync", "harness-subagent"):
            subprocess.run([str(environment / "bin" / helper), "--help"], cwd=outside, env=env, check=True)
        for cli in ("claude", "codex", "cursor", "opencode"):
            run("install", cli)
            installed = snapshot(home)
            run("install", cli)
            assert snapshot(home) == installed, f"Repeated install {cli} changed user files"
            run("uninstall", cli)
        print("Wheel smoke passed: isolated installation, packaged resources, previews, and integration lifecycle.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
