package registry

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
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
)

func writeManifest(t *testing.T, repoRoot, dirName, content string) string {
	t.Helper()
	toolDir := filepath.Join(repoRoot, "tools", dirName)
	if err := os.MkdirAll(toolDir, 0o755); err != nil {
		t.Fatalf("mkdir %s: %v", toolDir, err)
	}
	manifestPath := filepath.Join(toolDir, "tool.json")
	if err := os.WriteFile(manifestPath, []byte(content), 0o644); err != nil {
		t.Fatalf("write %s: %v", manifestPath, err)
	}
	return toolDir
}

func TestDiscoverTools_HappyPathAndSorted(t *testing.T) {
	repoRoot := t.TempDir()
	writeManifest(t, repoRoot, "zebra-sh", `{
		"name": "zebra-sh",
		"description": "Zebra bash tool",
		"lang": "bash",
		"entrypoints": ["zebra"],
		"required_deps": ["jq"],
		"optional_deps": ["fzf"]
	}`)
	writeManifest(t, repoRoot, "alpha-py", `{
		"name": "alpha-py",
		"description": "Alpha python tool",
		"lang": "python",
		"entrypoints": ["alpha"],
		"required_deps": ["ffmpeg"],
		"optional_deps": [],
		"min_python": "3.11"
	}`)
	writeManifest(t, repoRoot, "middle-go", `{
		"name": "middle-go",
		"description": "Middle go tool",
		"lang": "go",
		"entrypoints": ["middle"],
		"required_deps": [],
		"optional_deps": ["rg"]
	}`)

	tools, err := DiscoverTools(repoRoot)
	if err != nil {
		t.Fatalf("DiscoverTools unexpected error: %v", err)
	}
	if len(tools) != 3 {
		t.Fatalf("expected 3 tools, got %d", len(tools))
	}
	if tools[0].Name != "alpha-py" || tools[1].Name != "middle-go" || tools[2].Name != "zebra-sh" {
		t.Fatalf("unexpected sort order: %q, %q, %q", tools[0].Name, tools[1].Name, tools[2].Name)
	}
	if tools[0].MinPython != "3.11" {
		t.Fatalf("expected min_python 3.11, got %q", tools[0].MinPython)
	}
	expectedDir := filepath.Join(repoRoot, "tools", "alpha-py")
	if tools[0].Dir != expectedDir {
		t.Fatalf("expected Dir %q, got %q", expectedDir, tools[0].Dir)
	}
}

func TestDiscoverTools_GuardedFailures(t *testing.T) {
	t.Run("missing tools dir", func(t *testing.T) {
		if _, err := DiscoverTools(t.TempDir()); err == nil {
			t.Fatal("expected error when tools/ does not exist")
		}
	})

	cases := []struct {
		name     string
		manifest string
	}{
		{"invalid json", `{"name": "broken",`},
		{"missing name", `{"lang": "bash", "entrypoints": ["a"]}`},
		{"path traversal name", `{"name": "../evil", "lang": "bash", "entrypoints": ["a"]}`},
		{"missing lang", `{"name": "nolang", "entrypoints": ["a"]}`},
		{"unsupported lang", `{"name": "rusty", "lang": "rust", "entrypoints": ["a"]}`},
		{"missing entrypoints", `{"name": "noep", "lang": "bash", "entrypoints": []}`},
		{"invalid entrypoint", `{"name": "badep", "lang": "bash", "entrypoints": ["../bad"]}`},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			repoRoot := t.TempDir()
			writeManifest(t, repoRoot, "testtool", tc.manifest)
			if _, err := DiscoverTools(repoRoot); err == nil {
				t.Fatalf("expected error for %s, got nil", tc.name)
			}
		})
	}

	t.Run("duplicate names", func(t *testing.T) {
		repoRoot := t.TempDir()
		writeManifest(t, repoRoot, "dir-a", `{"name": "dup", "lang": "bash", "entrypoints": ["a"]}`)
		writeManifest(t, repoRoot, "dir-b", `{"name": "dup", "lang": "bash", "entrypoints": ["b"]}`)
		if _, err := DiscoverTools(repoRoot); err == nil {
			t.Fatal("expected error for duplicate tool names")
		}
	})
}

func TestInstallAndUninstallTool_DryRunZeroMutations(t *testing.T) {
	tmp := t.TempDir()
	repoRoot := filepath.Join(tmp, "repo")
	toolDir := writeManifest(t, repoRoot, "hello-sh", `{
		"name": "hello-sh",
		"description": "Hello bash",
		"lang": "bash",
		"entrypoints": ["hello-sh"]
	}`)
	scriptPath := filepath.Join(toolDir, "hello-sh")
	if err := os.WriteFile(scriptPath, []byte("#!/usr/bin/env bash\necho hi\n"), 0o644); err != nil {
		t.Fatalf("write script: %v", err)
	}

	binDir := filepath.Join(tmp, "nonexistent-bin")
	dataDir := filepath.Join(tmp, "nonexistent-data")
	var stdout, stderr bytes.Buffer

	cfg := Config{
		RepoRoot: repoRoot,
		BinDir:   binDir,
		DataDir:  dataDir,
		DryRun:   true,
		Stdout:   &stdout,
		Stderr:   &stderr,
	}

	tools, err := DiscoverTools(repoRoot)
	if err != nil {
		t.Fatalf("DiscoverTools: %v", err)
	}

	if err := InstallTool(cfg, tools[0]); err != nil {
		t.Fatalf("InstallTool dry-run failed: %v", err)
	}
	if _, err := os.Stat(binDir); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("dry-run must not create BinDir, stat err = %v", err)
	}
	if info, err := os.Stat(scriptPath); err != nil || info.Mode()&0o111 != 0 {
		t.Fatalf("dry-run must not chmod script (err=%v, mode=%v)", err, info.Mode())
	}
	if !strings.Contains(stdout.String(), "[dry-run]") {
		t.Fatalf("expected [dry-run] output, got %q", stdout.String())
	}

	// Verify python dry-run does not create DataDir/venvs either.
	pyDir := writeManifest(t, repoRoot, "py-tool", `{
		"name": "py-tool",
		"description": "Python dry-run test",
		"lang": "python",
		"entrypoints": ["py-tool"]
	}`)
	pyTool := ToolManifest{
		Name:        "py-tool",
		Lang:        "python",
		Entrypoints: []string{"py-tool"},
		Dir:         pyDir,
	}
	stdout.Reset()
	if err := InstallTool(cfg, pyTool); err != nil {
		t.Fatalf("InstallTool python dry-run failed: %v", err)
	}
	if _, err := os.Stat(dataDir); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("dry-run must not create DataDir, stat err = %v", err)
	}

	// Verify UninstallTool dry-run preserves existing files.
	if err := os.MkdirAll(binDir, 0o755); err != nil {
		t.Fatal(err)
	}
	linkPath := filepath.Join(binDir, "py-tool")
	if err := os.WriteFile(linkPath, []byte("stub"), 0o755); err != nil {
		t.Fatal(err)
	}
	venvDir := filepath.Join(dataDir, "venvs", "py-tool")
	if err := os.MkdirAll(venvDir, 0o755); err != nil {
		t.Fatal(err)
	}

	stdout.Reset()
	if err := UninstallTool(cfg, pyTool); err != nil {
		t.Fatalf("UninstallTool dry-run failed: %v", err)
	}
	if _, err := os.Stat(linkPath); err != nil {
		t.Fatalf("dry-run uninstall removed binary: %v", err)
	}
	if _, err := os.Stat(venvDir); err != nil {
		t.Fatalf("dry-run uninstall removed venv: %v", err)
	}
}

func TestInstallAndUninstallTool_BashTool(t *testing.T) {
	tmp := t.TempDir()
	repoRoot := filepath.Join(tmp, "repo")

	// Test script inside bin/<ep> without initial executable bit.
	toolDir := writeManifest(t, repoRoot, "greet", `{
		"name": "greet",
		"description": "Greeting bash script",
		"lang": "bash",
		"entrypoints": ["greet"]
	}`)
	binSubdir := filepath.Join(toolDir, "bin")
	if err := os.MkdirAll(binSubdir, 0o755); err != nil {
		t.Fatal(err)
	}
	scriptPath := filepath.Join(binSubdir, "greet")
	if err := os.WriteFile(scriptPath, []byte("#!/usr/bin/env bash\necho hello\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	binDir := filepath.Join(tmp, "local", "bin")
	dataDir := filepath.Join(tmp, "local", "share", "toolkit")
	var stdout, stderr bytes.Buffer
	cfg := Config{
		RepoRoot: repoRoot,
		BinDir:   binDir,
		DataDir:  dataDir,
		Stdout:   &stdout,
		Stderr:   &stderr,
	}

	tools, err := DiscoverTools(repoRoot)
	if err != nil {
		t.Fatalf("DiscoverTools: %v", err)
	}
	if IsInstalled(cfg, tools[0]) {
		t.Fatal("expected IsInstalled=false before install")
	}

	if err := InstallTool(cfg, tools[0]); err != nil {
		t.Fatalf("InstallTool: %v", err)
	}
	if !IsInstalled(cfg, tools[0]) {
		t.Fatal("expected IsInstalled=true after install")
	}

	dst := filepath.Join(binDir, "greet")
	target, err := os.Readlink(dst)
	if err != nil {
		t.Fatalf("Readlink %s: %v", dst, err)
	}
	if target != scriptPath {
		t.Fatalf("expected symlink target %q, got %q", scriptPath, target)
	}
	info, err := os.Stat(scriptPath)
	if err != nil || info.Mode()&0o111 == 0 {
		t.Fatalf("expected script to be executable, mode=%v err=%v", info.Mode(), err)
	}

	// Idempotent reinstall should succeed.
	if err := InstallTool(cfg, tools[0]); err != nil {
		t.Fatalf("reinstall failed: %v", err)
	}

	if err := UninstallTool(cfg, tools[0]); err != nil {
		t.Fatalf("UninstallTool: %v", err)
	}
	if IsInstalled(cfg, tools[0]) {
		t.Fatal("expected IsInstalled=false after uninstall")
	}
	if _, err := os.Lstat(dst); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("expected symlink removed, lstat err=%v", err)
	}

	// Guarded failure: missing bash entrypoint script.
	missingTool := ToolManifest{
		Name:        "missing-sh",
		Lang:        "bash",
		Entrypoints: []string{"does-not-exist"},
		Dir:         toolDir,
	}
	if err := InstallTool(cfg, missingTool); err == nil {
		t.Fatal("expected error for missing bash entrypoint")
	}
}

func TestInstallAndUninstallTool_GoTool(t *testing.T) {
	tmp := t.TempDir()
	repoRoot := filepath.Join(tmp, "repo")
	toolDir := writeManifest(t, repoRoot, "tinygo", `{
		"name": "tinygo",
		"description": "Tiny Go CLI",
		"lang": "go",
		"entrypoints": ["tinygo"]
	}`)
	if err := os.WriteFile(filepath.Join(toolDir, "go.mod"), []byte("module example.com/tinygo\n\ngo 1.23\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	cmdDir := filepath.Join(toolDir, "cmd", "tinygo")
	if err := os.MkdirAll(cmdDir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(cmdDir, "main.go"), []byte("package main\nfunc main() {}\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	binDir := filepath.Join(tmp, "bin")
	var stdout, stderr bytes.Buffer
	cfg := Config{
		RepoRoot: repoRoot,
		BinDir:   binDir,
		DataDir:  filepath.Join(tmp, "data"),
		Stdout:   &stdout,
		Stderr:   &stderr,
	}

	tools, err := DiscoverTools(repoRoot)
	if err != nil {
		t.Fatal(err)
	}
	if err := InstallTool(cfg, tools[0]); err != nil {
		t.Fatalf("InstallTool go: %v", err)
	}
	if !IsInstalled(cfg, tools[0]) {
		t.Fatal("expected go tool to be installed")
	}
	if err := UninstallTool(cfg, tools[0]); err != nil {
		t.Fatalf("UninstallTool go: %v", err)
	}
	if IsInstalled(cfg, tools[0]) {
		t.Fatal("expected go tool to be uninstalled")
	}
}

func TestDoctorTool(t *testing.T) {
	makeLookPath := func(present ...string) func(string) (string, error) {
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

	t.Run("all present", func(t *testing.T) {
		tool := ToolManifest{
			Name:         "media-dedup",
			Lang:         "python",
			Entrypoints:  []string{"media-dedup"},
			RequiredDeps: []string{"ffmpeg"},
			OptionalDeps: []string{"exiftool"},
		}
		res := DoctorTool(tool, makeLookPath("uv", "python3", "ffmpeg", "exiftool"))
		if res.Status != DoctorOK || res.HasErrors() {
			t.Fatalf("expected DoctorOK, got %+v", res)
		}
	})

	t.Run("python fallback without uv", func(t *testing.T) {
		tool := ToolManifest{
			Name:        "py-tool",
			Lang:        "python",
			Entrypoints: []string{"py-tool"},
		}
		res := DoctorTool(tool, makeLookPath("python3"))
		if res.Status != DoctorOK || res.HasErrors() {
			t.Fatalf("expected DoctorOK with python3 fallback, got %+v", res)
		}
	})

	t.Run("missing optional", func(t *testing.T) {
		tool := ToolManifest{
			Name:         "sh-tool",
			Lang:         "bash",
			Entrypoints:  []string{"sh-tool"},
			RequiredDeps: []string{"jq"},
			OptionalDeps: []string{"fzf"},
		}
		res := DoctorTool(tool, makeLookPath("bash", "jq"))
		if res.Status != DoctorMissingOptional || res.HasErrors() {
			t.Fatalf("expected DoctorMissingOptional without errors, got %+v", res)
		}
		if len(res.MissingOptional) != 1 || res.MissingOptional[0] != "fzf" {
			t.Fatalf("expected missing optional [fzf], got %v", res.MissingOptional)
		}
	})

	t.Run("missing required", func(t *testing.T) {
		tool := ToolManifest{
			Name:         "go-tool",
			Lang:         "go",
			Entrypoints:  []string{"go-tool"},
			RequiredDeps: []string{"git"},
			OptionalDeps: []string{"gh"},
		}
		res := DoctorTool(tool, makeLookPath("go"))
		if res.Status != DoctorMissingRequired || !res.HasErrors() {
			t.Fatalf("expected DoctorMissingRequired, got %+v", res)
		}
		if len(res.MissingRequired) != 1 || res.MissingRequired[0] != "git" {
			t.Fatalf("expected missing required [git], got %v", res.MissingRequired)
		}
	})

	t.Run("missing runtime", func(t *testing.T) {
		tool := ToolManifest{
			Name:        "py-tool",
			Lang:        "python",
			Entrypoints: []string{"py-tool"},
		}
		res := DoctorTool(tool, makeLookPath())
		if res.Status != DoctorMissingRequired || !res.HasErrors() {
			t.Fatalf("expected DoctorMissingRequired for missing runtime, got %+v", res)
		}
		if len(res.MissingRuntime) != 2 {
			t.Fatalf("expected missing runtime [uv python3], got %v", res.MissingRuntime)
		}
	})
}

func TestCheckUpdate_MockServer(t *testing.T) {
	assetName := fmt.Sprintf("toolkit-%s-%s", runtime.GOOS, runtime.GOARCH)
	if runtime.GOOS == "windows" {
		assetName += ".exe"
	}

	var statusOverride int
	var tagOverride string

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/repos/Cooper-Wallace/toolkit/releases/latest" {
			http.NotFound(w, r)
			return
		}
		if statusOverride != 0 {
			http.Error(w, "upstream error", statusOverride)
			return
		}
		payload := githubReleaseResponse{
			TagName: tagOverride,
			HTMLURL: "https://github.com/Cooper-Wallace/toolkit/releases/tag/" + tagOverride,
			Assets: []ReleaseAsset{
				{Name: assetName, BrowserDownloadURL: "https://example.invalid/" + assetName},
				{Name: "checksums.txt", BrowserDownloadURL: "https://example.invalid/checksums.txt"},
			},
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(payload)
	}))
	defer srv.Close()

	t.Run("update available", func(t *testing.T) {
		statusOverride = 0
		tagOverride = "v0.2.0"
		info, err := CheckUpdate("Cooper-Wallace/toolkit", "v0.1.0", srv.URL, srv.Client())
		if err != nil {
			t.Fatalf("CheckUpdate unexpected error: %v", err)
		}
		if !info.UpdateAvailable {
			t.Fatalf("expected UpdateAvailable=true, got %+v", info)
		}
		if info.LatestVersion != "v0.2.0" || info.AssetName != assetName || info.ChecksumURL == "" {
			t.Fatalf("unexpected ReleaseInfo: %+v", info)
		}
	})

	t.Run("up to date", func(t *testing.T) {
		statusOverride = 0
		tagOverride = "v0.2.0"
		info, err := CheckUpdate("Cooper-Wallace/toolkit", "v0.2.0", srv.URL, srv.Client())
		if err != nil {
			t.Fatalf("CheckUpdate unexpected error: %v", err)
		}
		if info.UpdateAvailable {
			t.Fatalf("expected UpdateAvailable=false when versions match, got %+v", info)
		}
	})

	t.Run("local newer than release", func(t *testing.T) {
		statusOverride = 0
		tagOverride = "v0.2.0"
		info, err := CheckUpdate("Cooper-Wallace/toolkit", "v0.3.0", srv.URL, srv.Client())
		if err != nil {
			t.Fatalf("CheckUpdate unexpected error: %v", err)
		}
		if info.UpdateAvailable {
			t.Fatalf("expected UpdateAvailable=false when local is newer, got %+v", info)
		}
	})

	t.Run("dev version triggers update", func(t *testing.T) {
		statusOverride = 0
		tagOverride = "v0.1.0"
		info, err := CheckUpdate("Cooper-Wallace/toolkit", "dev", srv.URL, srv.Client())
		if err != nil {
			t.Fatalf("CheckUpdate unexpected error: %v", err)
		}
		if !info.UpdateAvailable {
			t.Fatalf("expected UpdateAvailable=true for dev build, got %+v", info)
		}
	})

	t.Run("HTTP 404 guarded failure", func(t *testing.T) {
		statusOverride = http.StatusNotFound
		if _, err := CheckUpdate("Cooper-Wallace/toolkit", "v0.1.0", srv.URL, srv.Client()); err == nil {
			t.Fatal("expected error on HTTP 404")
		}
	})

	t.Run("HTTP 500 guarded failure", func(t *testing.T) {
		statusOverride = http.StatusInternalServerError
		if _, err := CheckUpdate("Cooper-Wallace/toolkit", "v0.1.0", srv.URL, srv.Client()); err == nil {
			t.Fatal("expected error on HTTP 500")
		}
	})

	t.Run("invalid repo guarded failure", func(t *testing.T) {
		if _, err := CheckUpdate("invalid-repo", "v0.1.0", srv.URL, srv.Client()); err == nil {
			t.Fatal("expected error for invalid repo string")
		}
	})
}

func TestParseChecksumAndVerifySHA256(t *testing.T) {
	payload := []byte("toolkit binary contents v0.2.0")
	sum := sha256.Sum256(payload)
	hexSum := hex.EncodeToString(sum[:])

	checksums := fmt.Sprintf("# release checksums\n%s  toolkit-linux-amd64\n%s *./toolkit-darwin-arm64\n", hexSum, strings.Repeat("a", 64))

	got, ok := ParseChecksum(checksums, "toolkit-linux-amd64")
	if !ok || got != hexSum {
		t.Fatalf("ParseChecksum failed: ok=%v got=%q want=%q", ok, got, hexSum)
	}
	gotDarwin, ok := ParseChecksum(checksums, "toolkit-darwin-arm64")
	if !ok || gotDarwin != strings.Repeat("a", 64) {
		t.Fatalf("ParseChecksum darwin failed: ok=%v got=%q", ok, gotDarwin)
	}
	if _, ok := ParseChecksum(checksums, "toolkit-windows-amd64.exe"); ok {
		t.Fatal("expected ParseChecksum=false for missing filename")
	}

	if err := VerifySHA256(payload, strings.ToUpper(hexSum)); err != nil {
		t.Fatalf("VerifySHA256 valid failed: %v", err)
	}
	if err := VerifySHA256(payload, strings.Repeat("0", 64)); err == nil {
		t.Fatal("expected VerifySHA256 mismatch error")
	}
	if err := VerifySHA256(payload, "not-hex"); err == nil {
		t.Fatal("expected VerifySHA256 invalid digest error")
	}
}

func TestDownloadAndVerifyUpdateAndReplaceExecutable(t *testing.T) {
	binPayload := []byte("new-toolkit-binary")
	sum := sha256.Sum256(binPayload)
	validHex := hex.EncodeToString(sum[:])

	assetName := fmt.Sprintf("toolkit-%s-%s", runtime.GOOS, runtime.GOARCH)
	if runtime.GOOS == "windows" {
		assetName += ".exe"
	}

	serveTampered := false
	var srv *httptest.Server
	srv = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/checksums.txt":
			fmt.Fprintf(w, "%s  %s\n", validHex, assetName)
		case "/" + assetName:
			if serveTampered {
				_, _ = w.Write([]byte("tampered-binary"))
				return
			}
			_, _ = w.Write(binPayload)
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()

	info := ReleaseInfo{
		CurrentVersion:  "v0.1.0",
		LatestVersion:   "v0.2.0",
		UpdateAvailable: true,
		AssetName:       assetName,
		AssetURL:        srv.URL + "/" + assetName,
		ChecksumURL:     srv.URL + "/checksums.txt",
	}

	got, err := DownloadAndVerifyUpdate(info, srv.Client())
	if err != nil {
		t.Fatalf("DownloadAndVerifyUpdate failed: %v", err)
	}
	if !bytes.Equal(got, binPayload) {
		t.Fatalf("downloaded payload mismatch")
	}

	// ReplaceExecutable test
	exePath := filepath.Join(t.TempDir(), "toolkit")
	if err := os.WriteFile(exePath, []byte("old-binary"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := ReplaceExecutable(exePath, got); err != nil {
		t.Fatalf("ReplaceExecutable failed: %v", err)
	}
	after, err := os.ReadFile(exePath)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(after, binPayload) {
		t.Fatalf("expected replaced binary, got %q", string(after))
	}

	// Tampered binary must fail SHA-256 verification.
	serveTampered = true
	if _, err := DownloadAndVerifyUpdate(info, srv.Client()); err == nil {
		t.Fatal("expected error for tampered binary")
	}
}

func TestConfigAndDiscovery_EdgeAndGuardedFailures(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)

	cfg, err := DefaultConfig("/tmp/repo")
	if err != nil {
		t.Fatalf("DefaultConfig failed: %v", err)
	}
	if cfg.BinDir != filepath.Join(home, ".local", "bin") {
		t.Fatalf("unexpected BinDir: %q", cfg.BinDir)
	}
	if cfg.DataDir != filepath.Join(home, ".local", "share", "toolkit") {
		t.Fatalf("unexpected DataDir: %q", cfg.DataDir)
	}

	norm, err := (Config{RepoRoot: "/tmp/repo"}).normalized()
	if err != nil {
		t.Fatalf("normalized failed: %v", err)
	}
	if norm.Stdout == nil || norm.Stderr == nil || norm.BinDir == "" || norm.DataDir == "" {
		t.Fatalf("normalized left defaults empty: %+v", norm)
	}

	if IsInstalled(cfg, ToolManifest{Name: "empty-ep", Lang: "bash"}) {
		t.Fatal("expected IsInstalled=false for empty entrypoints")
	}

	if _, err := DiscoverTools("   "); err == nil {
		t.Fatal("expected error for empty repoRoot")
	}

	notDirRoot := t.TempDir()
	if err := os.WriteFile(filepath.Join(notDirRoot, "tools"), []byte("file"), 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := DiscoverTools(notDirRoot); err == nil {
		t.Fatal("expected error when tools is a regular file")
	}
}

func TestInstallAndUninstallTool_PythonAndGuardedFailures(t *testing.T) {
	writeFakeTool := func(dir, name, script string) {
		t.Helper()
		p := filepath.Join(dir, name)
		if err := os.WriteFile(p, []byte("#!/bin/sh\nPATH=/usr/bin:/bin\n"+script), 0o755); err != nil {
			t.Fatal(err)
		}
	}

	t.Run("python install and uninstall with uv", func(t *testing.T) {
		tmp := t.TempDir()
		fakePath := filepath.Join(tmp, "fakebin")
		if err := os.MkdirAll(fakePath, 0o755); err != nil {
			t.Fatal(err)
		}
		writeFakeTool(fakePath, "uv", `
if [ "$1" = "venv" ]; then
  mkdir -p "$2/bin"
  printf '#!/bin/sh\nexit 0\n' > "$2/bin/python"
  chmod +x "$2/bin/python"
  exit 0
fi
if [ "$1" = "pip" ] && [ "$2" = "install" ]; then
  py_bin="$4"
  venv_bin="$(dirname "$py_bin")"
  printf '#!/bin/sh\necho pytool\n' > "$venv_bin/py-tool"
  chmod +x "$venv_bin/py-tool"
  exit 0
fi
exit 1
`)
		t.Setenv("PATH", fakePath)

		repoRoot := filepath.Join(tmp, "repo")
		toolDir := writeManifest(t, repoRoot, "py-tool", `{
			"name": "py-tool",
			"lang": "python",
			"entrypoints": ["py-tool"]
		}`)
		cfg := Config{
			RepoRoot: repoRoot,
			BinDir:   filepath.Join(tmp, "bin"),
			DataDir:  filepath.Join(tmp, "data"),
			Stdout:   &bytes.Buffer{},
			Stderr:   &bytes.Buffer{},
		}
		tool := ToolManifest{Name: "py-tool", Lang: "python", Entrypoints: []string{"py-tool"}, Dir: toolDir}

		if err := InstallTool(cfg, tool); err != nil {
			t.Fatalf("InstallTool python (uv) failed: %v", err)
		}
		if !IsInstalled(cfg, tool) {
			t.Fatal("expected python tool installed")
		}
		if err := UninstallTool(cfg, tool); err != nil {
			t.Fatalf("UninstallTool python failed: %v", err)
		}
		if IsInstalled(cfg, tool) {
			t.Fatal("expected python tool uninstalled")
		}
		if _, err := os.Stat(filepath.Join(cfg.DataDir, "venvs", "py-tool")); !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("expected venv removed, err=%v", err)
		}
	})

	t.Run("python fallback without uv", func(t *testing.T) {
		tmp := t.TempDir()
		fakePath := filepath.Join(tmp, "fakebin")
		if err := os.MkdirAll(fakePath, 0o755); err != nil {
			t.Fatal(err)
		}
		writeFakeTool(fakePath, "python3", `
if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then
  venv_dir="$3"
  mkdir -p "$venv_dir/bin"
  cat > "$venv_dir/bin/pip" <<'EOF'
#!/bin/sh
PATH=/usr/bin:/bin
venv_bin="$(dirname "$0")"
printf '#!/bin/sh\necho ok\n' > "$venv_bin/py-tool"
chmod +x "$venv_bin/py-tool"
EOF
  chmod +x "$venv_dir/bin/pip"
  exit 0
fi
exit 1
`)
		t.Setenv("PATH", fakePath)

		repoRoot := filepath.Join(tmp, "repo")
		toolDir := writeManifest(t, repoRoot, "py-tool", `{
			"name": "py-tool",
			"lang": "python",
			"entrypoints": ["py-tool"]
		}`)
		cfg := Config{
			RepoRoot: repoRoot,
			BinDir:   filepath.Join(tmp, "bin"),
			DataDir:  filepath.Join(tmp, "data"),
			Stdout:   &bytes.Buffer{},
			Stderr:   &bytes.Buffer{},
		}
		tool := ToolManifest{Name: "py-tool", Lang: "python", Entrypoints: []string{"py-tool"}, Dir: toolDir}

		// Dry-run fallback branch
		dryCfg := cfg
		dryCfg.DryRun = true
		if err := InstallTool(dryCfg, tool); err != nil {
			t.Fatalf("InstallTool python dry-run fallback failed: %v", err)
		}

		// Real fallback install
		if err := InstallTool(cfg, tool); err != nil {
			t.Fatalf("InstallTool python fallback failed: %v", err)
		}
		if !IsInstalled(cfg, tool) {
			t.Fatal("expected python fallback tool installed")
		}
	})

	t.Run("python guarded failures", func(t *testing.T) {
		tmp := t.TempDir()
		emptyPath := filepath.Join(tmp, "empty")
		if err := os.MkdirAll(emptyPath, 0o755); err != nil {
			t.Fatal(err)
		}
		t.Setenv("PATH", emptyPath)

		toolDir := writeManifest(t, filepath.Join(tmp, "repo"), "py-tool", `{
			"name": "py-tool",
			"lang": "python",
			"entrypoints": ["py-tool"]
		}`)
		cfg := Config{
			BinDir:  filepath.Join(tmp, "bin"),
			DataDir: filepath.Join(tmp, "data"),
			Stdout:  &bytes.Buffer{},
			Stderr:  &bytes.Buffer{},
		}
		tool := ToolManifest{Name: "py-tool", Lang: "python", Entrypoints: []string{"py-tool"}, Dir: toolDir}

		if err := InstallTool(cfg, tool); err == nil {
			t.Fatal("expected error when neither uv nor python3 is in PATH")
		}
		if err := InstallTool(cfg, ToolManifest{Name: "bad", Lang: "python", Entrypoints: []string{"bad"}}); err == nil {
			t.Fatal("expected error for empty Dir")
		}
		if err := InstallTool(cfg, ToolManifest{Name: "", Lang: "python", Entrypoints: []string{"bad"}, Dir: toolDir}); err == nil {
			t.Fatal("expected error for invalid manifest")
		}
		if err := UninstallTool(cfg, ToolManifest{Name: "", Lang: "python", Entrypoints: []string{"bad"}}); err == nil {
			t.Fatal("expected error for invalid manifest in UninstallTool")
		}
	})

	t.Run("go tool root package, dry-run, and missing toolchain", func(t *testing.T) {
		tmp := t.TempDir()
		repoRoot := filepath.Join(tmp, "repo")
		toolDir := writeManifest(t, repoRoot, "rootgo", `{
			"name": "rootgo",
			"lang": "go",
			"entrypoints": ["rootgo"]
		}`)
		if err := os.WriteFile(filepath.Join(toolDir, "go.mod"), []byte("module example.com/rootgo\n\ngo 1.23\n"), 0o644); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(toolDir, "main.go"), []byte("package main\nfunc main() {}\n"), 0o644); err != nil {
			t.Fatal(err)
		}
		cfg := Config{
			RepoRoot: repoRoot,
			BinDir:   filepath.Join(tmp, "bin"),
			DataDir:  filepath.Join(tmp, "data"),
			Stdout:   &bytes.Buffer{},
			Stderr:   &bytes.Buffer{},
		}
		tool := ToolManifest{Name: "rootgo", Lang: "go", Entrypoints: []string{"rootgo"}, Dir: toolDir}

		dryCfg := cfg
		dryCfg.DryRun = true
		if err := InstallTool(dryCfg, tool); err != nil {
			t.Fatalf("InstallTool go dry-run failed: %v", err)
		}

		if err := InstallTool(cfg, tool); err != nil {
			t.Fatalf("InstallTool go root package failed: %v", err)
		}

		// Guarded failure when go is not in PATH.
		emptyPath := filepath.Join(tmp, "empty")
		if err := os.MkdirAll(emptyPath, 0o755); err != nil {
			t.Fatal(err)
		}
		t.Setenv("PATH", emptyPath)
		if err := InstallTool(cfg, tool); err == nil {
			t.Fatal("expected error when go binary is missing from PATH")
		}
	})
}

func TestDoctorAndUpdate_GuardedFailures(t *testing.T) {
	// DoctorTool with unsupported lang and missing runtimes.
	res := DoctorTool(ToolManifest{Name: "weird", Lang: "ruby", Entrypoints: []string{"weird"}}, func(string) (string, error) {
		return "", errors.New("not found")
	})
	if res.Status != DoctorMissingRequired || !res.HasErrors() {
		t.Fatalf("expected DoctorMissingRequired for unsupported lang, got %+v", res)
	}

	bashMissing := DoctorTool(ToolManifest{Name: "sh", Lang: "bash", Entrypoints: []string{"sh"}}, func(string) (string, error) {
		return "", errors.New("not found")
	})
	if len(bashMissing.MissingRuntime) != 1 || bashMissing.MissingRuntime[0] != "bash" {
		t.Fatalf("expected missing bash runtime, got %+v", bashMissing)
	}

	// Semver and version comparison edge cases.
	if !isNewerVersion("v1.0.0-rc.1", "v1.0.1") {
		t.Fatal("expected v1.0.1 newer than v1.0.0-rc.1")
	}
	if isNewerVersion("v1.2", "v1.2") {
		t.Fatal("expected equal non-semver versions not newer")
	}
	if !isNewerVersion("v1.2", "v1.3") {
		t.Fatal("expected differing non-semver versions to trigger update")
	}
	if isNewerVersion("v1.0.0", "") {
		t.Fatal("expected empty latest version not newer")
	}

	// CheckUpdate malformed JSON and missing tag_name.
	badJSONSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte("{not-json"))
	}))
	defer badJSONSrv.Close()
	if _, err := CheckUpdate("Cooper-Wallace/toolkit", "v0.1.0", badJSONSrv.URL, badJSONSrv.Client()); err == nil {
		t.Fatal("expected error on malformed JSON")
	}

	noTagSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(`{"tag_name": ""}`))
	}))
	defer noTagSrv.Close()
	if _, err := CheckUpdate("Cooper-Wallace/toolkit", "v0.1.0", noTagSrv.URL, noTagSrv.Client()); err == nil {
		t.Fatal("expected error on empty tag_name")
	}

	// DownloadAndVerifyUpdate guarded failures.
	if _, err := DownloadAndVerifyUpdate(ReleaseInfo{LatestVersion: "v0.2.0"}, nil); err == nil {
		t.Fatal("expected error when AssetURL is empty")
	}
	if _, err := DownloadAndVerifyUpdate(ReleaseInfo{LatestVersion: "v0.2.0", AssetName: "a", AssetURL: "http://x"}, nil); err == nil {
		t.Fatal("expected error when ChecksumURL is empty")
	}

	errSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/missing-entry":
			_, _ = w.Write([]byte("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa  other-file\n"))
		case "/valid-checksum":
			_, _ = w.Write([]byte("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa  toolkit-bin\n"))
		default:
			http.Error(w, "nope", http.StatusInternalServerError)
		}
	}))
	defer errSrv.Close()

	if _, err := DownloadAndVerifyUpdate(ReleaseInfo{
		LatestVersion: "v0.2.0",
		AssetName:     "toolkit-bin",
		AssetURL:      errSrv.URL + "/500",
		ChecksumURL:   errSrv.URL + "/500",
	}, errSrv.Client()); err == nil {
		t.Fatal("expected error when checksums download returns HTTP 500")
	}

	if _, err := DownloadAndVerifyUpdate(ReleaseInfo{
		LatestVersion: "v0.2.0",
		AssetName:     "toolkit-bin",
		AssetURL:      errSrv.URL + "/500",
		ChecksumURL:   errSrv.URL + "/missing-entry",
	}, errSrv.Client()); err == nil {
		t.Fatal("expected error when asset is missing from checksums.txt")
	}

	if _, err := DownloadAndVerifyUpdate(ReleaseInfo{
		LatestVersion: "v0.2.0",
		AssetName:     "toolkit-bin",
		AssetURL:      errSrv.URL + "/500",
		ChecksumURL:   errSrv.URL + "/valid-checksum",
	}, errSrv.Client()); err == nil {
		t.Fatal("expected error when binary download returns HTTP 500")
	}

	// ReplaceExecutable via symlink and missing target dir.
	dir := t.TempDir()
	realBin := filepath.Join(dir, "real-toolkit")
	if err := os.WriteFile(realBin, []byte("old"), 0o755); err != nil {
		t.Fatal(err)
	}
	linkBin := filepath.Join(dir, "toolkit-link")
	if err := os.Symlink(realBin, linkBin); err != nil {
		t.Fatal(err)
	}
	if err := ReplaceExecutable(linkBin, []byte("new-via-symlink")); err != nil {
		t.Fatalf("ReplaceExecutable via symlink failed: %v", err)
	}
	got, err := os.ReadFile(realBin)
	if err != nil || string(got) != "new-via-symlink" {
		t.Fatalf("expected symlink target updated, got=%q err=%v", string(got), err)
	}
	if err := ReplaceExecutable(filepath.Join(dir, "no-such-dir", "toolkit"), []byte("x")); err == nil {
		t.Fatal("expected error when target directory does not exist")
	}
}
