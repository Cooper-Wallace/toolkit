# Project Agent Directives (`toolkit`)

`toolkit` is a modular collection of small, focused local developer and quality-of-life (QOL) CLI utilities (such as `media-dedup` and upcoming Google Drive helpers).

## Repository Layout

- `src/toolkit/`: Top-level Python package (`__init__.py`, `cli.py`) and tool subpackages (`src/toolkit/media_dedup/`, etc.).
- `tests/`: Automated unit and integration tests using `pytest`.
- `docs/`: Architecture and design documentation (`docs/architecture.md`).
- `install.sh`: Idempotent local installation script linking entrypoints into `$HOME/.local/bin`.

## Quality Gates

Before committing or marking work complete, verify all checks pass:

```bash
ruff check src tests
mypy src
pytest
```

- Test coverage must remain at or above `80%` (`fail_under = 80` in `pyproject.toml`).
- Every new CLI or destructive file operation must include guarded failure and dry-run tests.

## Engineering & Safety Conventions

- **Safe Dry-Run Defaults**: File-mutating tools and setup scripts (including `install.sh` and `media-dedup`) must default to non-destructive preview behavior or provide an explicit `--dry-run` mode, and prefer reversible quarantine/trash actions over permanent deletion.
- **Dynamic Path Resolution**: Never hardcode user home directories. Always resolve paths dynamically via `$HOME` in shell scripts and `Path.home()` in Python.
- **Deterministic CLI Design**: Keep subcommands and flags self-documenting, consistent, and cleanly decoupled behind `toolkit.cli` with lazy subpackage imports.
