# Project Agent Directives (`toolkit`)

`toolkit` is a polyglot monorepo of small, focused local developer and quality-of-life (QOL) CLI utilities (such as `media-dedup`) orchestrated by a Go manager CLI (`cmd/toolkit`).

## Repository Layout

- `cmd/toolkit/`: Go CLI entrypoint (`main.go`) implementing `list`, `install`, `uninstall`, `doctor`, `update`, and `version` subcommands.
- `internal/registry/`: Go tool discovery, `tool.json` manifest validation, isolated per-tool installer, health diagnostics, and GitHub Release updater.
- `tools/<name>/`: Self-contained polyglot tools, each with a `tool.json` manifest and its own language packaging:
  - Python tools: `pyproject.toml`, `src/<pkg>/`, `tests/` (installed into isolated per-tool virtualenvs under `$HOME/.local/share/toolkit/venvs/<name>`).
  - Go tools: `go.mod`, Go source and `*_test.go` files.
  - Bash tools: executable scripts declared in `tool.json`.
- `docs/`: Architecture and design documentation (`docs/architecture.md`).
- `install.sh`: Idempotent installer that builds `toolkit` into `$HOME/.local/bin/toolkit` and delegates selective/full tool installation.
- `.github/workflows/`: CI (`ci.yml`), Release packaging (`release.yml`), and Conventional Commit PR validation (`semantic-pr.yml`).

## `tool.json` Manifest Contract

Every tool under `tools/<name>/` MUST define a `tool.json` file conforming to `internal/registry.ToolManifest`:

- `name` (string, required): Unique tool directory/package identifier (no slashes or path traversal segments).
- `description` (string): Concise summary shown by `toolkit list`.
- `lang` (string, required): Runtime language — `"python"`, `"go"`, or `"bash"`.
- `entrypoints` (array of strings, required, non-empty): Executable names linked into `$HOME/.local/bin`.
- `required_deps` (array of strings): External system binaries required at runtime (checked by `toolkit doctor`).
- `optional_deps` (array of strings): Optional system binaries enhancing functionality (e.g., `ffmpeg`, `ffprobe`, `gio`).
- `min_python` (string, optional): Minimum Python version for `lang: "python"` tools (e.g., `"3.10"`).

## Quality Gates

Before committing or marking work complete, verify all applicable checks pass:

### Go CLI & Registry

```bash
test -z "$(gofmt -l cmd internal)"
go vet ./...
go test -v -race ./...
```

### Python Tools (for each `tools/*/pyproject.toml`)

```bash
cd tools/<name>
ruff check src tests
mypy src
pytest -v
```

- Test coverage for Python tools must remain at or above `80%` (`fail_under = 80` in `pyproject.toml`).
- Every new CLI or destructive file operation must include guarded failure and dry-run tests.

### Shell Installer

```bash
bash -n install.sh
./install.sh --dry-run --no-tools
```

## Engineering & Safety Conventions

- **Safe Dry-Run Defaults**: File-mutating tools and setup scripts (including `install.sh`, `toolkit install`, and `media-dedup`) must default to non-destructive preview behavior or support `--dry-run`, and prefer reversible quarantine/trash actions over permanent deletion.
- **Dynamic Path Resolution**: Never hardcode user home directories. Always resolve paths dynamically via `$HOME` in shell scripts, `os.UserHomeDir()` in Go, and `Path.home()` in Python.
- **Isolated Tool Environments**: Never install tool Python dependencies into a shared global/repo `.venv`. Keep each tool's packaging and virtual environment completely self-contained.
- **Conventional Commits**: PR titles and commits must follow Conventional Commits (`feat`, `fix`, `docs`, `refactor`, `test`, `ci`, `chore`, etc.) enforced by `.github/workflows/semantic-pr.yml`.
