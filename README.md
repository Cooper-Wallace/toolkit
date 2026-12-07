# toolkit

A lightweight collection of personal developer and quality-of-life (QOL) CLI utilities packaged under a unified `toolkit` entrypoint with standalone command aliases.

## Installation

Preview the installation without modifying files or symlinks:

```bash
./install.sh --dry-run
```

Install `toolkit` into a local `.venv` and link `toolkit` and `media-dedup` into `$HOME/.local/bin`:

```bash
./install.sh
```

Ensure `$HOME/.local/bin` is on your `PATH`.

## Available Tools

### `media-dedup`

Deduplicates images and videos across exact matches, perceptual similarity, watermark/crop variants, and multi-frame video hashes, with quality-based keeper selection, safe quarantine/trash handling, and smart subject-based renaming.

You can invoke it either directly as `media-dedup` or through the unified wrapper `toolkit media-dedup`.

```bash
# Preview duplicates in a directory without modifying any files
media-dedup ~/Pictures/inbox

# Quarantine lower-quality duplicates into .dedup-quarantine/
media-dedup ~/Pictures/inbox --apply --action quarantine

# Send duplicates to the system trash instead of quarantining
media-dedup ~/Pictures/inbox --apply --action trash

# Permanently delete duplicates (use with caution)
media-dedup ~/Pictures/inbox --apply --action delete

# Deduplicate and normalize filenames by inferred subject with sequential counters
media-dedup ~/Pictures/inbox --apply --rename --subject vacation
```

## Planned Tools

- `gdrive-import`: Automated ingestion and normalization of media/documents from Google Drive exports.
- `gdrive-stats`: Storage breakdown, duplicate/large-file reporting, and quota analytics for Google Drive directories.

## Development

```bash
pip install -e ".[dev]"
ruff check src tests
mypy src
pytest
```
