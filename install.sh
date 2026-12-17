#!/usr/bin/env bash
# Install host tools + Python package for PyPostX (fresh Linux / Ubuntu / Debian).
# Usage:
#   ./install.sh           # system deps + venv + editable install (runtime)
#   ./install.sh --dev     # also install pytest extras
#   ./install.sh --system-only   # only apt packages (rar, par2, python3)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

DEV=0
SYSTEM_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --dev) DEV=1 ;;
    --system-only) SYSTEM_ONLY=1 ;;
    -h|--help)
      echo "Usage: $0 [--dev] [--system-only]"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

need_cmd() {
  command -v "$1" >/dev/null 2>&1
}

install_system() {
  if ! need_cmd apt-get; then
    echo "apt-get not found. Install python3 (>=3.11), rar, and par2 manually." >&2
    return 0
  fi
  echo "==> Installing system packages (python3, venv, rar, par2)…"
  sudo apt-get update -y
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
    python3 \
    python3-venv \
    python3-pip \
    rar \
    par2
}

check_python() {
  if ! need_cmd python3; then
    echo "python3 is required (3.11+)." >&2
    exit 1
  fi
  local major minor
  major="$(python3 -c 'import sys; print(sys.version_info.major)')"
  minor="$(python3 -c 'import sys; print(sys.version_info.minor)')"
  if [[ "$major" -lt 3 ]] || { [[ "$major" -eq 3 ]] && [[ "$minor" -lt 11 ]]; }; then
    echo "Python 3.11+ required (found $(python3 --version))." >&2
    exit 1
  fi
  echo "Python OK: $(python3 --version)"
}

check_bins() {
  local missing=0
  for bin in rar par2; do
    if ! need_cmd "$bin"; then
      echo "Missing binary: $bin (expected on PATH, e.g. /usr/bin/$bin)" >&2
      missing=1
    else
      echo "Found: $(command -v "$bin")"
    fi
  done
  if [[ "$missing" -ne 0 ]]; then
    exit 1
  fi
}

install_python() {
  local venv="$ROOT/.venv"
  echo "==> Creating/using venv at $venv"
  python3 -m venv "$venv"
  # shellcheck disable=SC1091
  source "$venv/bin/activate"
  python -m pip install --upgrade pip setuptools wheel
  echo "==> Installing PyPostX (editable, no runtime pip deps)…"
  python -m pip install -e "$ROOT"
  # Keep requirements.txt documented even though it is empty of packages.
  if [[ -s "$ROOT/requirements.txt" ]] && grep -qvE '^\s*(#|$)' "$ROOT/requirements.txt"; then
    python -m pip install -r "$ROOT/requirements.txt"
  fi
  if [[ "$DEV" -eq 1 ]]; then
    echo "==> Installing dev requirements…"
    python -m pip install -e "${ROOT}[dev]"
    python -m pip install -r "$ROOT/requirements-dev.txt"
  fi
  echo
  echo "Done. Activate the venv (optional) and run the bot:"
  echo "  source $venv/bin/activate"
  echo "  ./pypostx"
  echo
  echo "Or without activating:"
  echo "  ./pypostx"
}

install_system
check_python
check_bins

if [[ "$SYSTEM_ONLY" -eq 1 ]]; then
  echo "System-only install finished."
  exit 0
fi

install_python
