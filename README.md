# toolkit

A polyglot monorepo of focused local developer and quality-of-life (QOL) CLI utilities, managed by a lightweight Go `toolkit` CLI and isolated per-tool runtimes.

## Overview

`toolkit` decouples tool discovery and installation from individual tool dependencies:

- **Go Manager CLI (`cmd/toolkit`, `internal/registry`)**: Discovers `tools/*/tool.json` manifests, installs tools into isolated environments under `$HOME/.local/share/toolkit`, links entrypoints into `$HOME/.local/bin`, runs health checks, and self-updates from GitHub Releases.
- **Standalone Polyglot Tools (`tools/<name>/`)**: Each utility lives in its own directory with its own `tool.json` manifest and runtime packaging (`pyproject.toml`, `go.mod`, or shell script), avoiding cross-tool dependency conflicts.

## Quick Installation

Preview the build and installation steps without modifying files or symlinks:

```bash
./install.sh --dry-run
```

Build the `toolkit` Go binary into `$HOME/.local/bin/toolkit` and install all tools under `tools/*`:

```bash
./install.sh
```

Selective installation options:

```bash
# Install only the `toolkit` Go CLI binary (no tools)
./install.sh --no-tools

# Install `toolkit` and only specific tool(s)
./install.sh media-dedup

# Explicitly install `toolkit` and all tools
./install.sh --all
```

Ensure `$HOME/.local/bin` is on your `PATH`.

## Direct Remote Install (Without Cloning)

Install a Python tool directly from GitHub with `uv`:

```bash
uv tool install "git+https://github.com/Cooper-Wallace/toolkit.git#subdirectory=tools/media-dedup"
```

## Go Manager CLI (`toolkit`)

Once `toolkit` is built and on your `PATH`, manage tools from anywhere inside or pointed at the repository:

```bash
# List available tools and their installation status
toolkit list

# Selectively install a tool into an isolated environment and link into $HOME/.local/bin
toolkit install media-dedup

# Uninstall a tool and clean up its symlinks and isolated environment
toolkit uninstall media-dedup

# Verify required/optional dependencies, symlinks, and runtime health
toolkit doctor

# Update the `toolkit` binary (and installed tools) from GitHub Releases
toolkit update
```

## Available Tools

### `media-dedup`

Deduplicates images and videos across exact SHA-256 matches, perceptual dHash similarity, watermark/crop variants, and multi-frame video hashes, with quality-based keeper selection, safe quarantine/trash handling, and smart subject-based filename renaming.

```bash
# Preview duplicates and renames in a directory without modifying any files
media-dedup ~/Pictures/inbox

# Execute cleanup: quarantine lower-quality duplicates into .dedup-quarantine/ and rename keepers
media-dedup ~/Pictures/inbox --apply

# Send duplicates to the system Trash instead of quarantining
media-dedup ~/Pictures/inbox --apply --trash

# Permanently delete duplicates (use with caution)
media-dedup ~/Pictures/inbox --apply --delete

# Deduplicate only (skip smart filename renaming)
media-dedup ~/Pictures/inbox --apply --no-rename

# Override the inferred subject label for sequential renaming
media-dedup ~/Pictures/inbox --apply --subject vacation
```

## Versioning & GitHub Releases

Releases are driven by SemVer Git tags (`v*`) via `.github/workflows/release.yml`:

- `toolkit` version metadata is embedded at build time with `-ldflags "-s -w -X main.Version=<tag>"` (defaulting to `dev` for untagged local builds).
- Tagged releases publish cross-compiled `toolkit` binaries (`linux/amd64`, `linux/arm64`, `darwin/amd64`, `darwin/arm64`, `windows/amd64`), Python tool wheels (`.whl`), any standalone Go tool binaries, a combined `tools-manifest.json`, and `checksums.txt` for SHA-256 verification.

## Planned Tools

- `gdrive-import`: Automated ingestion and normalization of media/documents from Google Drive exports.
- `gdrive-stats`: Storage breakdown, duplicate/large-file reporting, and quota analytics for Google Drive directories.

## Development

### Go CLI

```bash
gofmt -l cmd internal
go vet ./...
go test -v -race ./...
```

### Python Tools (e.g., `tools/media-dedup`)

```bash
cd tools/media-dedup
uv venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/ruff check src tests
.venv/bin/mypy src
.venv/bin/pytest -v
```
