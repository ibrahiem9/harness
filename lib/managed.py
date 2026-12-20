"""Compatibility import for checkout consumers; installation lives in the package."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from harness_cli.managed import *  # noqa: F401,F403
