#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="$HOME/.local/bin"
TOOLKIT_BIN="$BIN_DIR/toolkit"

DRY_RUN=0
INSTALL_ALL=0
NO_TOOLS=0
TOOLS=()

usage() {
    cat <<'EOF'
Usage: install.sh [OPTIONS] [TOOL...]

Build the `toolkit` Go CLI into $HOME/.local/bin/toolkit and selectively install
polyglot tools from tools/*.

Default behavior (no tool names and no --no-tools):
  Builds `toolkit` and installs all tools via `toolkit install --repo-root <repo> --all`.

Options:
  --dry-run   Preview all build and install steps without modifying files
  --all       Install `toolkit` CLI plus all tools under tools/*
  --no-tools  Build and install only the `toolkit` Go CLI binary
  -h, --help  Show this help message and exit

Arguments:
  TOOL        Optional tool name(s) under tools/ to install selectively
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        --all)
            INSTALL_ALL=1
            shift
            ;;
        --no-tools)
            NO_TOOLS=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        --)
            shift
            while [[ $# -gt 0 ]]; do
                TOOLS+=("$1")
                shift
            done
            ;;
        -*)
            echo "Error: Unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
        *)
            TOOLS+=("$1")
            shift
            ;;
    esac
done

if [[ "$NO_TOOLS" -eq 1 ]] && [[ "$INSTALL_ALL" -eq 1 || "${#TOOLS[@]}" -gt 0 ]]; then
    echo "Error: --no-tools cannot be combined with --all or positional tool names." >&2
    usage >&2
    exit 2
fi

if [[ "$INSTALL_ALL" -eq 1 && "${#TOOLS[@]}" -gt 0 ]]; then
    echo "Error: --all cannot be combined with positional tool names." >&2
    usage >&2
    exit 2
fi

run_cmd() {
    if [[ "$DRY_RUN" -eq 1 ]]; then
        printf '[dry-run]'
        printf ' %q' "$@"
        printf '\n'
    else
        "$@"
    fi
}

run_in_repo() {
    if [[ "$DRY_RUN" -eq 1 ]]; then
        printf '[dry-run] (cd %q &&' "$SCRIPT_DIR"
        printf ' %q' "$@"
        printf ')\n'
    else
        (cd "$SCRIPT_DIR" && "$@")
    fi
}

if [[ "$DRY_RUN" -eq 0 ]] && ! command -v go >/dev/null 2>&1; then
    echo "Error: Go toolchain ('go') is required to build toolkit." >&2
    exit 1
fi

VERSION="dev"
if command -v git >/dev/null 2>&1 && git -C "$SCRIPT_DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    VERSION="$(git -C "$SCRIPT_DIR" describe --tags --abbrev=0 2>/dev/null || echo "dev")"
fi

run_cmd mkdir -p "$BIN_DIR"
run_in_repo go build -ldflags "-s -w -X main.Version=${VERSION}" -o "$TOOLKIT_BIN" ./cmd/toolkit

if [[ "$NO_TOOLS" -eq 0 ]]; then
    install_args=(install --repo-root "$SCRIPT_DIR")
    if [[ "$DRY_RUN" -eq 1 ]]; then
        install_args+=(--dry-run)
    fi
    if [[ "${#TOOLS[@]}" -gt 0 ]]; then
        install_args+=("${TOOLS[@]}")
    else
        install_args+=(--all)
    fi
    run_cmd "$TOOLKIT_BIN" "${install_args[@]}"
fi

if [[ "$DRY_RUN" -eq 0 ]]; then
    echo "Installed toolkit (${VERSION}) into $TOOLKIT_BIN"
    if [[ ":${PATH}:" != *":${BIN_DIR}:"* ]]; then
        echo "Note: Ensure $BIN_DIR is on your PATH."
    fi
fi
