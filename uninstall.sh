#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

choose_python() {
  for py in python3 /usr/bin/python3 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
    if command -v "$py" >/dev/null 2>&1; then
      if "$py" -c 'import sys; sys.version_info >= (3, 9) or sys.exit(1)' 2>/dev/null; then
        command -v "$py"
        return 0
      fi
    fi
  done
  echo "[antigravity-cn] 需要 Python 3.9 或更高版本。" >&2
  return 1
}

PY_BIN="$(choose_python)"
exec "$PY_BIN" "$SCRIPT_DIR/antigravity-cn.py" uninstall "$@"
