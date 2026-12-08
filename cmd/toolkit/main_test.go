package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"

	"github.com/Cooper-Wallace/toolkit/internal/registry"
)

func setupTestRepo(t *testing.T) (repoRoot string, binDir string, dataDir string) {
	t.Helper()
	tmp := t.TempDir()
	repoRoot = filepath.Join(tmp, "repo")
	binDir = filepath.Join(tmp, "bin")
	dataDir = filepath.Join(tmp, "data")

	shDir := filepath.Join(repoRoot, "tools", "hello-sh")
	if err := os.MkdirAll(shDir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(shDir, "tool.json"), []byte(`{
		"name": "hello-sh",
		"description": "Hello bash tool",
		"lang": "bash",
		"entrypoints": ["hello-sh"],
		"required_deps": ["jq"],
		"optional_deps": ["fzf"]
	}`), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(shDir, "hello-sh"), []byte("#!/usr/bin/env bash\necho hi\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	pyDir := filepath.Join(repoRoot, "tools", "media-dedup")
	if err := os.MkdirAll(pyDir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(pyDir, "tool.json"), []byte(`{
		"name": "media-dedup",
		"description": "Deduplicate media files",
		"lang": "python",
		"entrypoints": ["media-dedup"],
		"required_deps": ["ffmpeg"],
		"optional_deps": [],
		"min_python": "3.11"
	}`), 0o644); err != nil {
		t.Fatal(err)
	}

	return repoRoot, binDir, dataDir
}

func makeLookPath(present ...string) func(string) (string, error) {
	set := make(map[string]bool, len(present))
	for _, p := range present {
		set[p] = true
	}
	return func(bin string) (string, error) {
		if set[bin] {
			return "/usr/bin/" + bin, nil
		}
		return "", errors.New("not found")
	}
}

func TestCLI_VersionAndHelp(t *testing.T) {
	origVersion := Version
	Version = "v0.1.2-test"
	defer func() { Version = origVersion }()

	for _, arg := range []string{"version", "-v", "--version"} {
		var stdout, stderr bytes.Buffer
		code := run([]string{arg}, &stdout, &stderr)
		if code != 0 {
			t.Fatalf("%s exited %d (stderr: %s)", arg, code, stderr.String())
		}
		if !strings.Contains(stdout.String(), "toolkit v0.1.2-test") {
			t.Fatalf("%s unexpected stdout: %q", arg, stdout.String())
		}
	}

	for _, arg := range []string{"help", "-h", "--help"} {
		var stdout, stderr bytes.Buffer
		code := run([]string{arg}, &stdout, &stderr)
		if code != 0 {
			t.Fatalf("%s exited %d (stderr: %s)", arg, code, stderr.String())
		}
		if !strings.Contains(stdout.String(), "Commands:") {
			t.Fatalf("%s unexpected stdout: %q", arg, stdout.String())
		}
	}
}

func TestCLI_UnknownCommandAndNoArgs(t *testing.T) {
	var stdout, stderr bytes.Buffer
	if code := run(nil, &stdout, &stderr); code != 2 {
		t.Fatalf("expected exit 2 for no args, got %d", code)
	}

	stdout.Reset()
	stderr.Reset()
	if code := run([]string{"nope"}, &stdout, &stderr); code != 2 {
		t.Fatalf("expected exit 2 for unknown command, got %d", code)
	}
	if !strings.Contains(stderr.String(), "unknown command") {
		t.Fatalf("expected unknown command message, got %q", stderr.String())
	}
}

func TestCLI_ListAndListJSON(t *testing.T) {
	repoRoot, binDir, dataDir := setupTestRepo(t)

	var stdout, stderr bytes.Buffer
	env := defaultEnv(&stdout, &stderr)
	env.binDir = binDir
	env.dataDir = dataDir

	code := runWithEnv([]string{"list", "--repo-root", repoRoot}, env)
	if code != 0 {
		t.Fatalf("list failed with %d: %s", code, stderr.String())
	}
	out := stdout.String()
	if !strings.Contains(out, "hello-sh") || !strings.Contains(out, "media-dedup") {
		t.Fatalf("expected both tools in list output, got:\n%s", out)
	}

	stdout.Reset()
	stderr.Reset()
	code = runWithEnv([]string{"list", "--json", "--repo-root", repoRoot}, env)
	if code != 0 {
		t.Fatalf("list --json failed with %d: %s", code, stderr.String())
	}

	var parsed []struct {
		registry.ToolManifest
		Installed bool `json:"installed"`
	}
	if err := json.Unmarshal(stdout.Bytes(), &parsed); err != nil {
		t.Fatalf("invalid JSON from list --json: %v\n%s", err, stdout.String())
	}
	if len(parsed) != 2 {
		t.Fatalf("expected 2 entries, got %d", len(parsed))
	}
	if parsed[0].Name != "hello-sh" || parsed[1].Name != "media-dedup" {
		t.Fatalf("unexpected tools in JSON: %+v", parsed)
	}
}

func TestCLI_Doctor(t *testing.T) {
	repoRoot, binDir, dataDir := setupTestRepo(t)

	t.Run("all healthy with missing optional only", func(t *testing.T) {
		var stdout, stderr bytes.Buffer
		env := defaultEnv(&stdout, &stderr)
		env.binDir = binDir
		env.dataDir = dataDir
		env.lookPath = makeLookPath("bash", "jq", "uv", "python3", "ffmpeg")

		code := runWithEnv([]string{"doctor", "--repo-root", repoRoot}, env)
		if code != 0 {
			t.Fatalf("expected doctor exit 0 when only optional missing, got %d (stderr=%s, stdout=%s)", code, stderr.String(), stdout.String())
		}
		if !strings.Contains(stdout.String(), "[WARN] hello-sh") || !strings.Contains(stdout.String(), "[OK] media-dedup") {
			t.Fatalf("unexpected doctor output:\n%s", stdout.String())
		}
	})

	t.Run("missing required returns exit 1", func(t *testing.T) {
		var stdout, stderr bytes.Buffer
		env := defaultEnv(&stdout, &stderr)
		env.binDir = binDir
		env.dataDir = dataDir
		env.lookPath = makeLookPath("bash", "uv")

		code := runWithEnv([]string{"doctor", "--repo-root", repoRoot, "media-dedup"}, env)
		if code != 1 {
			t.Fatalf("expected doctor exit 1 on missing required dep, got %d", code)
		}
		if !strings.Contains(stdout.String(), "[FAIL] media-dedup") || !strings.Contains(stdout.String(), "ffmpeg") {
			t.Fatalf("unexpected doctor failure output:\n%s", stdout.String())
		}
	})
}

func TestCLI_InstallDryRunAndUsage(t *testing.T) {
	repoRoot, binDir, dataDir := setupTestRepo(t)

	t.Run("missing args returns exit 2", func(t *testing.T) {
		var stdout, stderr bytes.Buffer
		env := defaultEnv(&stdout, &stderr)
		if code := runWithEnv([]string{"install", "--repo-root", repoRoot}, env); code != 2 {
			t.Fatalf("expected exit 2, got %d", code)
		}
	})

	t.Run("all combined with tool name returns exit 2", func(t *testing.T) {
		var stdout, stderr bytes.Buffer
		env := defaultEnv(&stdout, &stderr)
		if code := runWithEnv([]string{"install", "--all", "--repo-root", repoRoot, "hello-sh"}, env); code != 2 {
			t.Fatalf("expected exit 2, got %d", code)
		}
	})

	t.Run("unknown tool returns exit 1", func(t *testing.T) {
		var stdout, stderr bytes.Buffer
		env := defaultEnv(&stdout, &stderr)
		env.binDir = binDir
		env.dataDir = dataDir
		if code := runWithEnv([]string{"install", "--dry-run", "--repo-root", repoRoot, "nonexistent"}, env); code != 1 {
			t.Fatalf("expected exit 1, got %d", code)
		}
	})

	t.Run("install --dry-run --all writes nothing", func(t *testing.T) {
		var stdout, stderr bytes.Buffer
		env := defaultEnv(&stdout, &stderr)
		env.binDir = binDir
		env.dataDir = dataDir

		code := runWithEnv([]string{"install", "--dry-run", "--all", "--repo-root", repoRoot}, env)
		if code != 0 {
			t.Fatalf("install --dry-run --all failed (%d): %s", code, stderr.String())
		}
		if !strings.Contains(stdout.String(), "[dry-run]") {
			t.Fatalf("expected [dry-run] output, got:\n%s", stdout.String())
		}
		if _, err := os.Stat(binDir); !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("expected binDir not created during dry-run, stat err=%v", err)
		}
		if _, err := os.Stat(dataDir); !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("expected dataDir not created during dry-run, stat err=%v", err)
		}
	})

	t.Run("install and uninstall bash tool", func(t *testing.T) {
		var stdout, stderr bytes.Buffer
		env := defaultEnv(&stdout, &stderr)
		env.binDir = binDir
		env.dataDir = dataDir

		if code := runWithEnv([]string{"install", "--repo-root", repoRoot, "hello-sh"}, env); code != 0 {
			t.Fatalf("install hello-sh failed (%d): %s", code, stderr.String())
		}
		if _, err := os.Stat(filepath.Join(binDir, "hello-sh")); err != nil {
			t.Fatalf("expected installed hello-sh in binDir: %v", err)
		}

		stdout.Reset()
		stderr.Reset()
		if code := runWithEnv([]string{"uninstall", "--repo-root", repoRoot, "hello-sh"}, env); code != 0 {
			t.Fatalf("uninstall hello-sh failed (%d): %s", code, stderr.String())
		}
		if _, err := os.Lstat(filepath.Join(binDir, "hello-sh")); !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("expected hello-sh removed after uninstall, err=%v", err)
		}
	})
}

func TestCLI_RepoRootAutoDetection(t *testing.T) {
	repoRoot, _, _ := setupTestRepo(t)
	nested := filepath.Join(repoRoot, "tools", "hello-sh")

	// 1. $TOOLKIT_ROOT
	env := defaultEnv(&bytes.Buffer{}, &bytes.Buffer{})
	env.getenv = func(k string) string {
		if k == "TOOLKIT_ROOT" {
			return repoRoot
		}
		return ""
	}
	env.getwd = func() (string, error) { return t.TempDir(), nil }
	env.exePath = func() (string, error) { return filepath.Join(t.TempDir(), "toolkit"), nil }

	got, err := resolveRepoRoot("", env)
	if err != nil || got != repoRoot {
		t.Fatalf("TOOLKIT_ROOT resolve got=%q err=%v want=%q", got, err, repoRoot)
	}

	// 2. Walk up from CWD
	env.getenv = func(string) string { return "" }
	env.getwd = func() (string, error) { return nested, nil }
	got, err = resolveRepoRoot("", env)
	if err != nil || got != repoRoot {
		t.Fatalf("cwd walk-up resolve got=%q err=%v want=%q", got, err, repoRoot)
	}

	// 3. Walk up from executable location
	env.getwd = func() (string, error) { return t.TempDir(), nil }
	env.exePath = func() (string, error) { return filepath.Join(nested, "toolkit"), nil }
	got, err = resolveRepoRoot("", env)
	if err != nil || got != repoRoot {
		t.Fatalf("exe walk-up resolve got=%q err=%v want=%q", got, err, repoRoot)
	}
}

func TestCLI_UpdateCheckAndDryRun(t *testing.T) {
	origVersion := Version
	Version = "v0.1.0"
	defer func() { Version = origVersion }()

	assetName := fmt.Sprintf("toolkit-%s-%s", runtime.GOOS, runtime.GOARCH)
	if runtime.GOOS == "windows" {
		assetName += ".exe"
	}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprintf(w, `{
			"tag_name": "v0.2.0",
			"html_url": "https://github.com/Cooper-Wallace/toolkit/releases/tag/v0.2.0",
			"assets": [
				{"name": %q, "browser_download_url": "https://example.invalid/bin"},
				{"name": "checksums.txt", "browser_download_url": "https://example.invalid/checksums.txt"}
			]
		}`, assetName)
	}))
	defer srv.Close()

	var stdout, stderr bytes.Buffer
	env := defaultEnv(&stdout, &stderr)
	env.apiBaseURL = srv.URL
	env.httpClient = srv.Client()
	env.exePath = func() (string, error) { return "/tmp/fake-toolkit", nil }

	if code := runWithEnv([]string{"update", "--check"}, env); code != 0 {
		t.Fatalf("update --check failed (%d): %s", code, stderr.String())
	}
	if !strings.Contains(stdout.String(), "Update available: v0.1.0 -> v0.2.0") {
		t.Fatalf("unexpected update --check stdout: %q", stdout.String())
	}

	stdout.Reset()
	stderr.Reset()
	if code := runWithEnv([]string{"update", "--dry-run"}, env); code != 0 {
		t.Fatalf("update --dry-run failed (%d): %s", code, stderr.String())
	}
	if !strings.Contains(stdout.String(), "[dry-run] update v0.1.0 -> v0.2.0") {
		t.Fatalf("unexpected update --dry-run stdout: %q", stdout.String())
	}
}
