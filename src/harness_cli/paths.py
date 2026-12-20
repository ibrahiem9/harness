"""Package paths: configuration/state/cache stay separate from durable knowledge."""
import os
import sys
from pathlib import Path

RESOURCES = Path(__file__).resolve().parent / "resources"
TEMPLATES = Path(__file__).resolve().parent / "templates"
USER = Path(os.environ.get("HARNESS_USER_HOME", Path.home())).expanduser().resolve()
LEGACY = bool(os.environ.get("HARNESS_HOME"))
CONFIG = Path(os.environ.get("HARNESS_HOME") or os.environ.get("HARNESS_CONFIG_DIR") or Path(os.environ.get("XDG_CONFIG_HOME", USER / ".config")) / "harness").expanduser().resolve()
STATE = Path(os.environ.get("HARNESS_STATE_DIR") or (CONFIG / "state" if LEGACY else Path(os.environ.get("XDG_STATE_HOME", USER / ".local/state")) / "harness")).expanduser().resolve()
BUILD = Path(os.environ.get("HARNESS_BUILD_DIR") or (CONFIG / "build" if LEGACY else Path(os.environ.get("XDG_CACHE_HOME", USER / ".cache")) / "harness")).expanduser().resolve()
DATA = Path(os.environ.get("HARNESS_DATA_DIR") or Path(os.environ.get("XDG_DATA_HOME", USER / ".local/share")) / "harness").expanduser().resolve()
SECRETS = CONFIG / "secrets.env"
if LEGACY and not SECRETS.exists():
    SECRETS = Path(os.environ.get("XDG_CONFIG_HOME", USER / ".config")) / "harness/secrets.env"


def environment():
    return {**os.environ, "HARNESS_HOME": str(CONFIG), "HARNESS_STATE_DIR": str(STATE),
            "HARNESS_BUILD_DIR": str(BUILD), "HARNESS_DATA_DIR": str(DATA),
            "HARNESS_RESOURCE_DIR": str(RESOURCES), "HARNESS_SECRETS_FILE": str(SECRETS),
            "HARNESS_PYTHON": sys.executable}
