#!/usr/bin/env bash
# Synchronize user memory before the agent reads it; never block startup.
. "$(dirname "$0")/../lib/common.sh"
"${HARNESS_PYTHON:-python3}" "$HARNESS_RESOURCE_DIR/bin/memsync" >/dev/null 2>&1 || true
exit 0
