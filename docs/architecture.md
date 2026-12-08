# Architecture

`toolkit` uses a polyglot monorepo architecture: a single zero-dependency Go manager CLI (`toolkit`) coordinates discovery, isolated installation, health verification, and self-updates for independent tools under `tools/<name>/`.

## Repository Layout

```text
toolkit/
├── go.mod                      # Go module definition (github.com/Cooper-Wallace/toolkit)
├── install.sh                  # Idempotent Go build + selective tool installer
├── cmd/
│   └── toolkit/                # Go CLI entrypoint (`toolkit list|install|uninstall|doctor|update`)
├── internal/
│   └── registry/               # Manifest parser, isolated installers, diagnostics, updater
├── tools/
│   └── media-dedup/            # Self-contained Python tool
│       ├── tool.json           # Tool manifest consumed by Go registry & release workflow
│       ├── pyproject.toml      # Isolated package metadata, ruff/mypy/pytest config
│       ├── src/media_dedup/    # Media deduplication & smart renamer package
│       └── tests/              # Automated pytest suite
├── docs/
│   └── architecture.md         # System, manifest, packaging, and pipeline documentation
└── .github/
    └── workflows/              # CI (`ci.yml`), Release (`release.yml`), PR lint (`semantic-pr.yml`)
```

## Polyglot Design & `tool.json` Schema

Each tool resides in its own subdirectory `tools/<name>/` and declares its runtime contract in `tools/<name>/tool.json`:

```json
{
  "name": "media-dedup",
  "description": "Local image and video deduplication (SHA-256, dHash, watermark/crop detection) and smart subject-based filename renamer",
  "lang": "python",
  "entrypoints": ["media-dedup"],
  "required_deps": [],
  "optional_deps": ["ffmpeg", "ffprobe", "gio"],
  "min_python": "3.10"
}
```

### Schema Fields

| Field | Type | Required | Description |
| :--- | :--- | :--- | :--- |
| `name` | `string` | Yes | Unique tool identifier; must not contain `/` or `..`. |
| `description` | `string` | No | Human-readable summary displayed by `toolkit list`. |
| `lang` | `string` | Yes | Runtime type: `"python"`, `"go"`, or `"bash"`. |
| `entrypoints` | `string[]` | Yes | Non-empty list of executable names exposed in `$HOME/.local/bin`. |
| `required_deps` | `string[]` | No | External binaries required on `PATH` (verified by `toolkit doctor`). |
| `optional_deps` | `string[]` | No | External binaries that unlock extra capabilities (warned if absent). |
| `min_python` | `string` | No | Minimum Python `major.minor` version for `"python"` tools. |

## Isolated Per-Tool Installation

To eliminate dependency conflicts across tools:

- **Go Manager Binary**: `install.sh` compiles `./cmd/toolkit` with `-ldflags "-s -w -X main.Version=<tag|dev>"` into `$HOME/.local/bin/toolkit`.
- **Python Tools (`lang: "python"`)**: `toolkit install` provisions an isolated virtualenv per tool at `$HOME/.local/share/toolkit/venvs/<tool-name>/` (preferring `uv` when available, falling back to `python3 -m venv` + `pip`) and symlinks each declared entrypoint from the virtualenv's `bin/` directory into `$HOME/.local/bin/<entrypoint>`.
- **Go Tools (`lang: "go"`)**: `toolkit install` compiles the tool module into `$HOME/.local/share/toolkit/bin/<tool-name>/` (or `$HOME/.local/bin/`) and exposes its entrypoints in `$HOME/.local/bin`.
- **Bash Tools (`lang: "bash"`)**: `toolkit install` validates executable permissions and links entrypoints into `$HOME/.local/bin`.
- **Remote Direct Installation**: Python tools remain directly installable without cloning via `uv tool install "git+https://github.com/Cooper-Wallace/toolkit.git#subdirectory=tools/<name>"`.

## GitHub Release Asset Packaging

Pushing a `v*` tag triggers `.github/workflows/release.yml`, which produces a self-contained release payload in `dist/`:

1. **Cross-Compiled `toolkit` Binaries**: `CGO_ENABLED=0` binaries for `linux/amd64`, `linux/arm64`, `darwin/amd64`, `darwin/arm64`, and `windows/amd64` with `main.Version` injected via `-ldflags`.
2. **Python Tool Wheels**: Built per `tools/*/pyproject.toml` via `uv build --wheel --out-dir ../../dist`.
3. **Standalone Go Tool Binaries**: Cross-compiled for any `tools/*/go.mod` module.
4. **Release Manifest & Integrity Verification**:
   - `tools-manifest.json`: Aggregates all `tools/*/tool.json` manifests alongside the release `"version"` tag.
   - `checksums.txt`: `sha256sum` digests for every release asset, verified by `toolkit update` prior to binary replacement.

## `media-dedup` Multi-Stage Pipeline

`media-dedup` processes a target directory through a progressive, safety-first pipeline designed to catch exact copies as well as re-encoded, cropped, or watermarked derivatives while keeping the highest-quality asset:

1. **Discovery & Exact SHA-256 Hashing**:
   Walks supported image and video files and computes streaming SHA-256 digests to group byte-identical duplicates immediately with minimal compute.
2. **Perceptual Image dHash & Watermark/Crop Variant Detection**:
   Computes difference hashes (dHash) across full frames and cropped interior regions so resized, recompressed, bordered, or corner-watermarked variants cluster together accurately.
3. **Video Multi-Frame dHash**:
   Samples representative frames across video timelines via `ffmpeg`/`ffprobe` and compares multi-frame perceptual signatures to identify re-encoded or trimmed video duplicates.
4. **Quality Ranking**:
   Scores each duplicate cluster member by resolution, pixel/frame fidelity, format characteristics, and file size to deterministically select the best keeper and mark the rest as duplicates.
5. **Safe Quarantine (Default Mutating Action)**:
   Defaults to dry-run previewing; when `--apply` is enabled, moves duplicates to `.dedup-quarantine/` (or routes to system Trash with `--trash` or permanent deletion with `--delete`), preserving recoverability by default.
6. **Smart Filename Classification & Counter Renaming**:
   By default (unless `--no-rename` is passed), classifies and renames retained assets using normalized subject labels (inferred from parent directory or overridden via `--subject`) and deterministic sequential counters (e.g., `<subject>-001.<ext>`).

## Adding a New Tool

1. Create `tools/<tool-name>/tool.json` with valid manifest metadata.
2. Add the language-specific project files (`pyproject.toml` + `src/` + `tests/`, `go.mod`, or executable bash script).
3. Run the language-appropriate quality gates (`ruff`, `mypy`, `pytest` or `gofmt`, `go vet`, `go test`).
4. Verify discovery and installation with `toolkit list`, `toolkit install --dry-run <tool-name>`, and `toolkit doctor`.
