#!/usr/bin/env bash
# All state and credentials live outside the checkout; restore uses named baselines.
set -euo pipefail
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
exec "${PYTHON_BIN:-python3}" -B "$repo/build/demo_control.py" "$@"
