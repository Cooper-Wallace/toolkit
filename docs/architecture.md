# Architecture

`toolkit` is structured as a modular `src/`-layout Python package designed to host independent, single-purpose QOL CLI tools under one repository without tight coupling between tools.

## Package Layout

```text
toolkit/
├── install.sh                 # Idempotent venv + $HOME/.local/bin symlink installer
├── pyproject.toml             # Package metadata, entrypoints, ruff/mypy/pytest config
├── docs/
│   └── architecture.md        # System and pipeline documentation
├── src/
│   └── toolkit/
│       ├── __init__.py        # Package version (__version__)
│       ├── cli.py             # Top-level dispatcher (`toolkit <tool> [args...]`)
│       └── media_dedup/       # Image & video deduplication tool
└── tests/                     # Automated pytest suite
```

## `media-dedup` Multi-Stage Pipeline

`media-dedup` processes a target directory through a progressive, safety-first pipeline designed to catch exact copies as well as re-encoded, cropped, or watermarked derivatives while keeping the highest-quality asset:

1. **Discovery & Exact SHA-256 Hashing**:
   Walks supported image and video files and computes streaming SHA-256 digests to group byte-identical duplicates immediately with minimal compute.
2. **Perceptual Image dHash & Watermark/Crop Variant Detection**:
   Computes difference hashes (dHash) across full frames and cropped interior regions so resized, recompressed, bordered, or corner-watermarked variants cluster together accurately.
3. **Video Multi-Frame dHash**:
   Samples representative frames across video timelines and compares multi-frame perceptual signatures to identify re-encoded or trimmed video duplicates.
4. **Quality Ranking**:
   Scores each duplicate cluster member by resolution, pixel/frame fidelity, format characteristics, and file size to deterministically select the best keeper and mark the rest as duplicates.
5. **Safe Quarantine (Default Mutating Action)**:
   Defaults to dry-run previewing; when `--apply` is enabled, moves duplicates to `.dedup-quarantine/` (or routes to trash/delete when explicitly requested), preserving recoverability.
6. **Smart Filename Classification & Counter Renaming**:
   Optionally classifies and renames retained assets using normalized subject labels and deterministic sequential counters (e.g., `<subject>-001.<ext>`) to eliminate camera/download noise.

## Plugging New Tools Into `src/toolkit/`

Future QOL tools (such as `gdrive-import` and `gdrive-stats`) integrate cleanly with minimal boilerplate:

1. Create a new subpackage under `src/toolkit/<tool_name>/` with a `cli.py` exposing `main(argv: list[str] | None = None) -> int`.
2. Register the tool in `src/toolkit/cli.py` using a lazy import inside the dispatch branch so `toolkit --help` stays fast and isolated from optional/heavy tool imports.
3. Optionally expose a standalone script entrypoint under `[project.scripts]` in `pyproject.toml` and add its symlink in `install.sh`.
4. Add unit and dry-run/failure-mode tests under `tests/`.
