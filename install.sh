#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$SCRIPT_DIR/.venv"
BIN_DIR="$HOME/.local/bin"
DRY_RUN=0

usage() {
    cat <<'EOF'
Usage: install.sh [OPTIONS]

Install toolkit into a local virtual environment (.venv) and create symlinks
in $HOME/.local/bin for `toolkit` and `media-dedup`.

Options:
  --dry-run   Print the actions that would be performed without modifying anything
  -h, --help  Show this help message and exit
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Error: Unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

run_cmd() {
    if [[ "$DRY_RUN" -eq 1 ]]; then
        printf '[dry-run]'
        printf ' %q' "$@"
        printf '\n'
    else
        "$@"
    fi
}

if command -v uv >/dev/null 2>&1; then
    if [[ ! -d "$VENV_DIR" ]]; then
        run_cmd uv venv "$VENV_DIR"
    fi
    run_cmd uv pip install --python "$VENV_DIR/bin/python" -e "$SCRIPT_DIR"
else
    if [[ ! -d "$VENV_DIR" ]]; then
        run_cmd python3 -m venv "$VENV_DIR"
    fi
    run_cmd "$VENV_DIR/bin/pip" install -e "$SCRIPT_DIR"
fi

run_cmd mkdir -p "$BIN_DIR"

for tool in toolkit media-dedup; do
    target="$VENV_DIR/bin/$tool"
    link_path="$BIN_DIR/$tool"
    run_cmd ln -sfn "$target" "$link_path"
done

if [[ "$DRY_RUN" -eq 0 ]]; then
    echo "Installed toolkit into $VENV_DIR and linked commands into $BIN_DIR"
fi
