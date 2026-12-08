package registry

import (
	"bufio"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"time"
)

const (
	// DefaultGitHubAPIBaseURL is the default GitHub REST API base URL.
	DefaultGitHubAPIBaseURL = "https://api.github.com"

	// DefaultUpdateRepo is the default GitHub repository for self-updates.
	DefaultUpdateRepo = "Cooper-Wallace/toolkit"
)

// ToolManifest represents the metadata parsed from tools/<name>/tool.json.
type ToolManifest struct {
	Name         string   `json:"name"`
	Description  string   `json:"description"`
	Lang         string   `json:"lang"`
	Entrypoints  []string `json:"entrypoints"`
	RequiredDeps []string `json:"required_deps"`
	OptionalDeps []string `json:"optional_deps"`
	MinPython    string   `json:"min_python,omitempty"`
	Dir          string   `json:"-"`
}

// Config controls installation, uninstallation, and output behavior.
type Config struct {
	RepoRoot string
	BinDir   string
	DataDir  string
	DryRun   bool
	Stdout   io.Writer
	Stderr   io.Writer
}

// DefaultConfig returns a Config initialized with user-home-relative defaults.
func DefaultConfig(repoRoot string) (Config, error) {
	home, err := os.UserHomeDir()
	if err != nil {
		return Config{}, fmt.Errorf("resolve user home directory: %w", err)
	}
	return Config{
		RepoRoot: repoRoot,
		BinDir:   filepath.Join(home, ".local", "bin"),
		DataDir:  filepath.Join(home, ".local", "share", "toolkit"),
		Stdout:   os.Stdout,
		Stderr:   os.Stderr,
	}, nil
}

func (c Config) normalized() (Config, error) {
	out := c
	if out.Stdout == nil {
		out.Stdout = os.Stdout
	}
	if out.Stderr == nil {
		out.Stderr = os.Stderr
	}
	if out.BinDir == "" || out.DataDir == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return Config{}, fmt.Errorf("resolve user home directory: %w", err)
		}
		if out.BinDir == "" {
			out.BinDir = filepath.Join(home, ".local", "bin")
		}
		if out.DataDir == "" {
			out.DataDir = filepath.Join(home, ".local", "share", "toolkit")
		}
	}
	return out, nil
}

// Validate checks that a ToolManifest has required fields and valid values.
func (m ToolManifest) Validate() error {
	name := strings.TrimSpace(m.Name)
	if name == "" {
		return errors.New("manifest missing required field: name")
	}
	if name == "." || name == ".." || strings.ContainsAny(name, "/\\") {
		return fmt.Errorf("manifest has invalid tool name %q", m.Name)
	}
	switch m.Lang {
	case "python", "go", "bash":
	case "":
		return fmt.Errorf("tool %q missing required field: lang", m.Name)
	default:
		return fmt.Errorf("tool %q has unsupported lang %q (expected python, go, or bash)", m.Name, m.Lang)
	}
	if len(m.Entrypoints) == 0 {
		return fmt.Errorf("tool %q missing required field: entrypoints", m.Name)
	}
	for _, ep := range m.Entrypoints {
		trimmed := strings.TrimSpace(ep)
		if trimmed == "" || trimmed == "." || trimmed == ".." || strings.ContainsAny(trimmed, "/\\") {
			return fmt.Errorf("tool %q has invalid entrypoint %q", m.Name, ep)
		}
	}
	return nil
}

// DiscoverTools scans <repoRoot>/tools/*/tool.json, validates manifests, and returns them sorted by Name.
func DiscoverTools(repoRoot string) ([]ToolManifest, error) {
	if strings.TrimSpace(repoRoot) == "" {
		return nil, errors.New("repoRoot must not be empty")
	}
	toolsDir := filepath.Join(repoRoot, "tools")
	info, err := os.Stat(toolsDir)
	if err != nil {
		return nil, fmt.Errorf("tools directory %s: %w", toolsDir, err)
	}
	if !info.IsDir() {
		return nil, fmt.Errorf("tools path %s is not a directory", toolsDir)
	}

	pattern := filepath.Join(toolsDir, "*", "tool.json")
	matches, err := filepath.Glob(pattern)
	if err != nil {
		return nil, fmt.Errorf("glob manifests: %w", err)
	}

	tools := make([]ToolManifest, 0, len(matches))
	seen := make(map[string]string, len(matches))
	for _, manifestPath := range matches {
		data, err := os.ReadFile(manifestPath)
		if err != nil {
			return nil, fmt.Errorf("read %s: %w", manifestPath, err)
		}
		var m ToolManifest
		if err := json.Unmarshal(data, &m); err != nil {
			return nil, fmt.Errorf("parse %s: %w", manifestPath, err)
		}
		if err := m.Validate(); err != nil {
			return nil, fmt.Errorf("invalid manifest %s: %w", manifestPath, err)
		}
		absDir, err := filepath.Abs(filepath.Dir(manifestPath))
		if err != nil {
			return nil, fmt.Errorf("resolve directory for %s: %w", manifestPath, err)
		}
		m.Dir = absDir
		if prev, exists := seen[m.Name]; exists {
			return nil, fmt.Errorf("duplicate tool name %q in %s and %s", m.Name, prev, manifestPath)
		}
		seen[m.Name] = manifestPath
		tools = append(tools, m)
	}

	sort.Slice(tools, func(i, j int) bool {
		return tools[i].Name < tools[j].Name
	})
	return tools, nil
}

// IsInstalled reports whether all entrypoints for tool exist in cfg.BinDir.
func IsInstalled(cfg Config, tool ToolManifest) bool {
	if len(tool.Entrypoints) == 0 {
		return false
	}
	norm, err := cfg.normalized()
	if err != nil {
		return false
	}
	for _, ep := range tool.Entrypoints {
		if _, err := os.Stat(filepath.Join(norm.BinDir, ep)); err != nil {
			return false
		}
	}
	return true
}

// InstallTool installs a tool according to its language runtime into cfg.BinDir and cfg.DataDir.
func InstallTool(cfg Config, tool ToolManifest) error {
	if err := tool.Validate(); err != nil {
		return err
	}
	if strings.TrimSpace(tool.Dir) == "" {
		return fmt.Errorf("tool %q has empty directory path", tool.Name)
	}
	norm, err := cfg.normalized()
	if err != nil {
		return err
	}

	if !norm.DryRun {
		if err := os.MkdirAll(norm.BinDir, 0o755); err != nil {
			return fmt.Errorf("create bin directory %s: %w", norm.BinDir, err)
		}
	} else {
		fmt.Fprintf(norm.Stdout, "[dry-run] mkdir -p %s\n", norm.BinDir)
	}

	switch tool.Lang {
	case "python":
		return installPythonTool(norm, tool)
	case "go":
		return installGoTool(norm, tool)
	case "bash":
		return installBashTool(norm, tool)
	default:
		return fmt.Errorf("unsupported lang %q for tool %q", tool.Lang, tool.Name)
	}
}

func installPythonTool(cfg Config, tool ToolManifest) error {
	venvsRoot := filepath.Join(cfg.DataDir, "venvs")
	venvDir := filepath.Join(venvsRoot, tool.Name)
	venvPython := filepath.Join(venvDir, "bin", "python")

	uvPath, uvErr := exec.LookPath("uv")
	useUV := uvErr == nil

	if cfg.DryRun {
		fmt.Fprintf(cfg.Stdout, "[dry-run] mkdir -p %s\n", venvsRoot)
		if useUV {
			fmt.Fprintf(cfg.Stdout, "[dry-run] %s venv %s\n", uvPath, venvDir)
			fmt.Fprintf(cfg.Stdout, "[dry-run] %s pip install --python %s -e %s\n", uvPath, venvPython, tool.Dir)
		} else {
			fmt.Fprintf(cfg.Stdout, "[dry-run] python3 -m venv %s\n", venvDir)
			fmt.Fprintf(cfg.Stdout, "[dry-run] %s -e %s\n", filepath.Join(venvDir, "bin", "pip")+" install", tool.Dir)
		}
		for _, ep := range tool.Entrypoints {
			src := filepath.Join(venvDir, "bin", ep)
			dst := filepath.Join(cfg.BinDir, ep)
			fmt.Fprintf(cfg.Stdout, "[dry-run] ln -sfn %s %s\n", src, dst)
		}
		return nil
	}

	if err := os.MkdirAll(venvsRoot, 0o755); err != nil {
		return fmt.Errorf("create venvs directory %s: %w", venvsRoot, err)
	}

	if useUV {
		if _, err := os.Stat(venvDir); errors.Is(err, os.ErrNotExist) {
			if err := runCmd(cfg, tool.Dir, uvPath, "venv", venvDir); err != nil {
				return fmt.Errorf("create uv venv for %s: %w", tool.Name, err)
			}
		}
		if err := runCmd(cfg, tool.Dir, uvPath, "pip", "install", "--python", venvPython, "-e", tool.Dir); err != nil {
			return fmt.Errorf("install python tool %s with uv: %w", tool.Name, err)
		}
	} else {
		pythonPath, pyErr := exec.LookPath("python3")
		if pyErr != nil {
			return fmt.Errorf("neither uv nor python3 found in PATH for %s", tool.Name)
		}
		if _, err := os.Stat(venvDir); errors.Is(err, os.ErrNotExist) {
			if err := runCmd(cfg, tool.Dir, pythonPath, "-m", "venv", venvDir); err != nil {
				return fmt.Errorf("create venv for %s: %w", tool.Name, err)
			}
		}
		pipPath := filepath.Join(venvDir, "bin", "pip")
		if err := runCmd(cfg, tool.Dir, pipPath, "install", "-e", tool.Dir); err != nil {
			return fmt.Errorf("install python tool %s with pip: %w", tool.Name, err)
		}
	}

	for _, ep := range tool.Entrypoints {
		src := filepath.Join(venvDir, "bin", ep)
		if _, err := os.Stat(src); err != nil {
			return fmt.Errorf("expected entrypoint %s not found after installing %s: %w", src, tool.Name, err)
		}
		dst := filepath.Join(cfg.BinDir, ep)
		if err := replaceSymlink(src, dst); err != nil {
			return fmt.Errorf("symlink %s -> %s: %w", dst, src, err)
		}
	}
	return nil
}

func installGoTool(cfg Config, tool ToolManifest) error {
	goBin, goErr := exec.LookPath("go")
	if !cfg.DryRun && goErr != nil {
		return fmt.Errorf("go toolchain not found in PATH for %s", tool.Name)
	}
	if goBin == "" {
		goBin = "go"
	}

	for _, ep := range tool.Entrypoints {
		pkg := "."
		cmdSubdir := filepath.Join(tool.Dir, "cmd", ep)
		if info, err := os.Stat(cmdSubdir); err == nil && info.IsDir() {
			pkg = "./cmd/" + ep
		}
		outPath := filepath.Join(cfg.BinDir, ep)
		if cfg.DryRun {
			fmt.Fprintf(cfg.Stdout, "[dry-run] (cd %s && %s build -ldflags=-s -w -o %s %s)\n", tool.Dir, goBin, outPath, pkg)
			continue
		}
		if err := runCmd(cfg, tool.Dir, goBin, "build", "-ldflags=-s -w", "-o", outPath, pkg); err != nil {
			return fmt.Errorf("build go tool %s (%s): %w", tool.Name, ep, err)
		}
	}
	return nil
}

func installBashTool(cfg Config, tool ToolManifest) error {
	for _, ep := range tool.Entrypoints {
		src, info, err := findBashEntrypoint(tool.Dir, ep)
		if err != nil {
			return err
		}
		dst := filepath.Join(cfg.BinDir, ep)
		needsChmod := info.Mode()&0o111 == 0

		if cfg.DryRun {
			if needsChmod {
				fmt.Fprintf(cfg.Stdout, "[dry-run] chmod +x %s\n", src)
			}
			fmt.Fprintf(cfg.Stdout, "[dry-run] ln -sfn %s %s\n", src, dst)
			continue
		}

		if needsChmod {
			if err := os.Chmod(src, info.Mode()|0o755); err != nil {
				return fmt.Errorf("chmod %s: %w", src, err)
			}
		}
		if err := replaceSymlink(src, dst); err != nil {
			return fmt.Errorf("symlink %s -> %s: %w", dst, src, err)
		}
	}
	return nil
}

func findBashEntrypoint(toolDir, ep string) (string, os.FileInfo, error) {
	candidates := []string{
		filepath.Join(toolDir, ep),
		filepath.Join(toolDir, "bin", ep),
	}
	for _, candidate := range candidates {
		info, err := os.Stat(candidate)
		if err == nil && !info.IsDir() {
			return candidate, info, nil
		}
	}
	return "", nil, fmt.Errorf("bash entrypoint %q not found in %s or %s", ep, toolDir, filepath.Join(toolDir, "bin"))
}

func replaceSymlink(target, linkPath string) error {
	if _, err := os.Lstat(linkPath); err == nil {
		if err := os.Remove(linkPath); err != nil {
			return err
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return err
	}
	return os.Symlink(target, linkPath)
}

func runCmd(cfg Config, dir, name string, args ...string) error {
	cmd := exec.Command(name, args...)
	cmd.Dir = dir
	cmd.Stdout = cfg.Stdout
	cmd.Stderr = cfg.Stderr
	return cmd.Run()
}

// UninstallTool removes a tool's entrypoints from cfg.BinDir and (for Python tools) its isolated venv.
func UninstallTool(cfg Config, tool ToolManifest) error {
	if err := tool.Validate(); err != nil {
		return err
	}
	norm, err := cfg.normalized()
	if err != nil {
		return err
	}

	for _, ep := range tool.Entrypoints {
		linkPath := filepath.Join(norm.BinDir, ep)
		if _, err := os.Lstat(linkPath); err == nil {
			if norm.DryRun {
				fmt.Fprintf(norm.Stdout, "[dry-run] rm %s\n", linkPath)
			} else if err := os.Remove(linkPath); err != nil {
				return fmt.Errorf("remove entrypoint %s: %w", linkPath, err)
			}
		} else if !errors.Is(err, os.ErrNotExist) {
			return fmt.Errorf("stat entrypoint %s: %w", linkPath, err)
		}
	}

	if tool.Lang == "python" {
		venvDir := filepath.Join(norm.DataDir, "venvs", tool.Name)
		if _, err := os.Stat(venvDir); err == nil {
			if norm.DryRun {
				fmt.Fprintf(norm.Stdout, "[dry-run] rm -rf %s\n", venvDir)
			} else if err := os.RemoveAll(venvDir); err != nil {
				return fmt.Errorf("remove venv %s: %w", venvDir, err)
			}
		} else if !errors.Is(err, os.ErrNotExist) {
			return fmt.Errorf("stat venv %s: %w", venvDir, err)
		}
	}

	return nil
}

// DoctorStatus describes the overall health of a tool's runtime and dependencies.
type DoctorStatus string

const (
	DoctorOK              DoctorStatus = "ok"
	DoctorMissingOptional DoctorStatus = "missing_optional"
	DoctorMissingRequired DoctorStatus = "missing_required"
)

// DoctorResult summarizes runtime and dependency checks for a tool.
type DoctorResult struct {
	Tool            string       `json:"tool"`
	Lang            string       `json:"lang"`
	Status          DoctorStatus `json:"status"`
	RuntimeFound    []string     `json:"runtime_found,omitempty"`
	MissingRuntime  []string     `json:"missing_runtime,omitempty"`
	MissingRequired []string     `json:"missing_required,omitempty"`
	MissingOptional []string     `json:"missing_optional,omitempty"`
}

// HasErrors returns true when required dependencies or the language runtime are missing.
func (r DoctorResult) HasErrors() bool {
	return r.Status == DoctorMissingRequired
}

// DoctorTool verifies that the tool's language runtime, required deps, and optional deps are available.
func DoctorTool(tool ToolManifest, lookPath func(string) (string, error)) DoctorResult {
	if lookPath == nil {
		lookPath = exec.LookPath
	}

	res := DoctorResult{
		Tool:   tool.Name,
		Lang:   tool.Lang,
		Status: DoctorOK,
	}

	switch tool.Lang {
	case "python":
		for _, bin := range []string{"uv", "python3"} {
			if _, err := lookPath(bin); err == nil {
				res.RuntimeFound = append(res.RuntimeFound, bin)
			}
		}
		if len(res.RuntimeFound) == 0 {
			res.MissingRuntime = []string{"uv", "python3"}
		}
	case "go":
		if _, err := lookPath("go"); err == nil {
			res.RuntimeFound = []string{"go"}
		} else {
			res.MissingRuntime = []string{"go"}
		}
	case "bash":
		if _, err := lookPath("bash"); err == nil {
			res.RuntimeFound = []string{"bash"}
		} else {
			res.MissingRuntime = []string{"bash"}
		}
	default:
		res.MissingRuntime = []string{tool.Lang}
	}

	for _, dep := range tool.RequiredDeps {
		if _, err := lookPath(dep); err != nil {
			res.MissingRequired = append(res.MissingRequired, dep)
		}
	}
	for _, dep := range tool.OptionalDeps {
		if _, err := lookPath(dep); err != nil {
			res.MissingOptional = append(res.MissingOptional, dep)
		}
	}

	switch {
	case len(res.MissingRuntime) > 0 || len(res.MissingRequired) > 0:
		res.Status = DoctorMissingRequired
	case len(res.MissingOptional) > 0:
		res.Status = DoctorMissingOptional
	default:
		res.Status = DoctorOK
	}

	return res
}

// ReleaseAsset describes a downloadable asset from a GitHub Release.
type ReleaseAsset struct {
	Name               string `json:"name"`
	BrowserDownloadURL string `json:"browser_download_url"`
}

// ReleaseInfo summarizes the latest GitHub release and whether an update is available.
type ReleaseInfo struct {
	CurrentVersion  string `json:"current_version"`
	LatestVersion   string `json:"latest_version"`
	UpdateAvailable bool   `json:"update_available"`
	HTMLURL         string `json:"html_url"`
	AssetName       string `json:"asset_name,omitempty"`
	AssetURL        string `json:"asset_url,omitempty"`
	ChecksumURL     string `json:"checksum_url,omitempty"`
}

type githubReleaseResponse struct {
	TagName string         `json:"tag_name"`
	HTMLURL string         `json:"html_url"`
	Assets  []ReleaseAsset `json:"assets"`
}

// CheckUpdate queries GitHub's latest release API and checks if a newer version is available.
func CheckUpdate(repo string, currentVersion string, apiBaseURL string, httpClient *http.Client) (ReleaseInfo, error) {
	if strings.TrimSpace(repo) == "" || !strings.Contains(repo, "/") {
		return ReleaseInfo{}, fmt.Errorf("invalid repository %q (expected owner/name)", repo)
	}
	if strings.TrimSpace(apiBaseURL) == "" {
		apiBaseURL = DefaultGitHubAPIBaseURL
	}
	base := strings.TrimRight(apiBaseURL, "/")
	if httpClient == nil {
		httpClient = &http.Client{Timeout: 15 * time.Second}
	}

	endpoint := fmt.Sprintf("%s/repos/%s/releases/latest", base, repo)
	req, err := http.NewRequest(http.MethodGet, endpoint, nil)
	if err != nil {
		return ReleaseInfo{}, fmt.Errorf("build release request: %w", err)
	}
	req.Header.Set("Accept", "application/vnd.github+json")
	req.Header.Set("User-Agent", "toolkit-cli")

	resp, err := httpClient.Do(req)
	if err != nil {
		return ReleaseInfo{}, fmt.Errorf("fetch latest release from %s: %w", endpoint, err)
	}
	defer resp.Body.Close()

	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		snippet, _ := io.ReadAll(io.LimitReader(resp.Body, 4096))
		return ReleaseInfo{}, fmt.Errorf("github releases API returned HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(snippet)))
	}

	var release githubReleaseResponse
	if err := json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&release); err != nil {
		return ReleaseInfo{}, fmt.Errorf("decode release response: %w", err)
	}
	if strings.TrimSpace(release.TagName) == "" {
		return ReleaseInfo{}, errors.New("release response missing tag_name")
	}

	expectedAsset := fmt.Sprintf("toolkit-%s-%s", runtime.GOOS, runtime.GOARCH)
	if runtime.GOOS == "windows" {
		expectedAsset += ".exe"
	}

	info := ReleaseInfo{
		CurrentVersion:  currentVersion,
		LatestVersion:   release.TagName,
		UpdateAvailable: isNewerVersion(currentVersion, release.TagName),
		HTMLURL:         release.HTMLURL,
	}

	for _, asset := range release.Assets {
		switch asset.Name {
		case expectedAsset:
			info.AssetName = asset.Name
			info.AssetURL = asset.BrowserDownloadURL
		case "checksums.txt":
			info.ChecksumURL = asset.BrowserDownloadURL
		}
	}

	return info, nil
}

func isNewerVersion(current, latest string) bool {
	cur := strings.TrimSpace(current)
	lat := strings.TrimSpace(latest)
	if lat == "" {
		return false
	}
	if cur == "" || cur == "dev" {
		return true
	}

	curParts, curOK := parseSemver(cur)
	latParts, latOK := parseSemver(lat)
	if curOK && latOK {
		for i := 0; i < 3; i++ {
			if latParts[i] > curParts[i] {
				return true
			}
			if latParts[i] < curParts[i] {
				return false
			}
		}
		return false
	}

	return strings.TrimPrefix(cur, "v") != strings.TrimPrefix(lat, "v")
}

func parseSemver(v string) ([3]int, bool) {
	var parts [3]int
	v = strings.TrimPrefix(strings.TrimSpace(v), "v")
	if idx := strings.IndexAny(v, "-+"); idx >= 0 {
		v = v[:idx]
	}
	segs := strings.Split(v, ".")
	if len(segs) != 3 {
		return parts, false
	}
	for i, seg := range segs {
		n, err := strconv.Atoi(seg)
		if err != nil || n < 0 {
			return parts, false
		}
		parts[i] = n
	}
	return parts, true
}

// ParseChecksum extracts the SHA-256 hex digest for filename from a checksums.txt payload.
func ParseChecksum(checksumsContent string, filename string) (string, bool) {
	target := filepath.Base(strings.TrimSpace(filename))
	if target == "" || target == "." {
		return "", false
	}

	scanner := bufio.NewScanner(strings.NewReader(checksumsContent))
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		fields := strings.Fields(line)
		if len(fields) < 2 {
			continue
		}
		digest := strings.ToLower(fields[0])
		entryName := strings.TrimPrefix(fields[1], "*")
		entryName = strings.TrimPrefix(entryName, "./")
		if entryName == target || filepath.Base(entryName) == target {
			if len(digest) == 64 && isValidHex(digest) {
				return digest, true
			}
		}
	}
	return "", false
}

func isValidHex(s string) bool {
	_, err := hex.DecodeString(s)
	return err == nil
}

// VerifySHA256 verifies that data hashes to expectedHex using SHA-256.
func VerifySHA256(data []byte, expectedHex string) error {
	expected := strings.ToLower(strings.TrimSpace(expectedHex))
	if len(expected) != 64 || !isValidHex(expected) {
		return fmt.Errorf("invalid expected SHA-256 digest %q", expectedHex)
	}
	sum := sha256.Sum256(data)
	actual := hex.EncodeToString(sum[:])
	if subtle.ConstantTimeCompare([]byte(actual), []byte(expected)) != 1 {
		return fmt.Errorf("SHA-256 mismatch: got %s, expected %s", actual, expected)
	}
	return nil
}

// DownloadAndVerifyUpdate downloads the release binary and checksums.txt, verifies SHA-256, and returns the binary bytes.
func DownloadAndVerifyUpdate(info ReleaseInfo, httpClient *http.Client) ([]byte, error) {
	if info.AssetURL == "" || info.AssetName == "" {
		return nil, fmt.Errorf("no release binary asset found for %s/%s (release page: %s)", runtime.GOOS, runtime.GOARCH, info.HTMLURL)
	}
	if info.ChecksumURL == "" {
		return nil, fmt.Errorf("no checksums.txt asset found for release %s", info.LatestVersion)
	}
	if httpClient == nil {
		httpClient = &http.Client{Timeout: 60 * time.Second}
	}

	checksumBytes, err := downloadBytes(httpClient, info.ChecksumURL, 1<<20)
	if err != nil {
		return nil, fmt.Errorf("download checksums.txt: %w", err)
	}
	expectedHex, ok := ParseChecksum(string(checksumBytes), info.AssetName)
	if !ok {
		return nil, fmt.Errorf("checksum for %s not found in checksums.txt", info.AssetName)
	}

	binaryBytes, err := downloadBytes(httpClient, info.AssetURL, 128<<20)
	if err != nil {
		return nil, fmt.Errorf("download %s: %w", info.AssetName, err)
	}
	if err := VerifySHA256(binaryBytes, expectedHex); err != nil {
		return nil, fmt.Errorf("verify %s: %w", info.AssetName, err)
	}
	return binaryBytes, nil
}

func downloadBytes(client *http.Client, rawURL string, maxBytes int64) ([]byte, error) {
	req, err := http.NewRequest(http.MethodGet, rawURL, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("User-Agent", "toolkit-cli")
	resp, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()

	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, fmt.Errorf("HTTP %d from %s", resp.StatusCode, rawURL)
	}
	data, err := io.ReadAll(io.LimitReader(resp.Body, maxBytes+1))
	if err != nil {
		return nil, err
	}
	if int64(len(data)) > maxBytes {
		return nil, fmt.Errorf("response exceeded maximum size of %d bytes", maxBytes)
	}
	return data, nil
}

// ReplaceExecutable atomically replaces targetPath with newBinaryBytes.
func ReplaceExecutable(targetPath string, newBinaryBytes []byte) error {
	resolved, err := filepath.EvalSymlinks(targetPath)
	if err != nil {
		resolved = targetPath
	}
	dir := filepath.Dir(resolved)
	tmpFile, err := os.CreateTemp(dir, ".toolkit-update-*")
	if err != nil {
		return fmt.Errorf("create temp file in %s: %w", dir, err)
	}
	tmpPath := tmpFile.Name()
	cleanup := true
	defer func() {
		if cleanup {
			_ = os.Remove(tmpPath)
		}
	}()

	if _, err := tmpFile.Write(newBinaryBytes); err != nil {
		_ = tmpFile.Close()
		return fmt.Errorf("write update binary: %w", err)
	}
	if err := tmpFile.Chmod(0o755); err != nil {
		_ = tmpFile.Close()
		return fmt.Errorf("chmod update binary: %w", err)
	}
	if err := tmpFile.Close(); err != nil {
		return fmt.Errorf("close temp binary: %w", err)
	}
	if err := os.Rename(tmpPath, resolved); err != nil {
		return fmt.Errorf("replace executable %s: %w", resolved, err)
	}
	cleanup = false
	return nil
}
