#!/usr/bin/env bash
set -euo pipefail
harness_root="${HARNESS_HOME:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)}"
exec "$harness_root/bin/harness" memory-hook
