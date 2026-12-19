#!/usr/bin/env bash
# Initial application passwords only; never rebuilds or resets a database.
set -euo pipefail

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
exec "${PYTHON_BIN:-python3}" "$repo/app/provision_admin.py" --demo "$@"
