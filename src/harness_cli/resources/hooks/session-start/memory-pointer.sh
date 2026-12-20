#!/usr/bin/env bash
# Exact repository identity; no parent-directory memory fallback.
. "$(dirname "$0")/../lib/common.sh"
exec "${HARNESS_PYTHON:-python3}" -m harness_cli memory-hook
