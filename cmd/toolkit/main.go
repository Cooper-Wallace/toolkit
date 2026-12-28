package main

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"text/tabwriter"

	"github.com/Cooper-Wallace/toolkit/internal/registry"
)

// Version is injected at build time via -ldflags "-X main.Version=vX.Y.Z".
var Version = "dev"

type cliEnv struct {
	stdout     io.Writer
	stderr     io.Writer
	apiBaseURL string
	httpClient *http.Client
	lookPath   func(string) (string, error)
	exePath    func() (string, error)
	getenv     func(string) string
	getwd      func() (string, error)
	binDir     string
	dataDir    string
}

func defaultEnv(stdout, stderr io.Writer) cliEnv {
	return cliEnv{
		stdout:     stdout,
		stderr:     stderr,
		apiBaseURL: registry.DefaultGitHubAPIBaseURL,
		lookPath:   exec.LookPath,
		exePath:    os.Executable,
		getenv:     os.Getenv,
		getwd:      os.Getwd,
	}
}

func main() {
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr))
}

func run(args []string, stdout, stderr io.Writer) int {
	return runWithEnv(args, defaultEnv(stdout, stderr))
}

func runWithEnv(args []string, env cliEnv) int {
	if env.stdout == nil {
		env.stdout = os.Stdout
	}
	if env.stderr == nil {
		env.stderr = os.Stderr
	}
	if env.lookPath == nil {
		env.lookPath = exec.LookPath
	}
	if env.exePath == nil {
		env.exePath = os.Executable
	}
	if env.getenv == nil {
		env.getenv = os.Getenv
	}
	if env.getwd == nil {
		env.getwd = os.Getwd
	}

	if len(args) == 0 {
		printUsage(env.stderr)
		return 2
	}

	cmd := args[0]
	rest := args[1:]

	switch cmd {
	case "help", "-h", "--help":
		printUsage(env.stdout)
		return 0
	case "version", "-v", "--version":
		fmt.Fprintf(env.stdout, "toolkit %s\n", Version)
		return 0
	case "list":
		return cmdList(rest, env)
	case "install":
		return cmdInstall(rest, env)
	case "uninstall":
		return cmdUninstall(rest, env)
	case "doctor":
		return cmdDoctor(rest, env)
	case "update":
		return cmdUpdate(rest, env)
	default:
		fmt.Fprintf(env.stderr, "Error: unknown command %q\n\n", cmd)
		printUsage(env.stderr)
		return 2
	}
}

func printUsage(w io.Writer) {
	fmt.Fprint(w, `toolkit - Polyglot local developer tool manager

Usage:
  toolkit <command> [options] [arguments]

Commands:
  list       List available tools and installation status
  install    Install one or more tools (or --all)
  uninstall  Uninstall one or more tools
  doctor     Check runtime and dependency health for tools
  update     Check for and apply self-updates from GitHub Releases
  version    Print toolkit version
  help       Show this help message

Options:
  -h, --help     Show help
  -v, --version  Show version

Run "toolkit <command> --help" for command-specific options.
`)
}

func newFlagSet(name string, env cliEnv, usageFn func()) *flag.FlagSet {
	fs := flag.NewFlagSet(name, flag.ContinueOnError)
	fs.SetOutput(env.stderr)
	if usageFn != nil {
		fs.Usage = usageFn
	}
	return fs
}

func resolveRepoRoot(explicit string, env cliEnv) (string, error) {
	if strings.TrimSpace(explicit) != "" {
		return filepath.Abs(explicit)
	}
	if root := strings.TrimSpace(env.getenv("TOOLKIT_ROOT")); root != "" {
		return filepath.Abs(root)
	}
	if cwd, err := env.getwd(); err == nil {
		if found, ok := walkUpForTools(cwd); ok {
			return found, nil
		}
	}
	if exe, err := env.exePath(); err == nil {
		resolved := exe
		if sym, symErr := filepath.EvalSymlinks(exe); symErr == nil {
			resolved = sym
		}
		if found, ok := walkUpForTools(filepath.Dir(resolved)); ok {
			return found, nil
		}
	}
	return "", errors.New("could not locate toolkit repository root (tools/ directory); pass --repo-root or set $TOOLKIT_ROOT")
}

func walkUpForTools(startDir string) (string, bool) {
	dir, err := filepath.Abs(startDir)
	if err != nil {
		return "", false
	}
	for {
		info, err := os.Stat(filepath.Join(dir, "tools"))
		if err == nil && info.IsDir() {
			return dir, true
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			return "", false
		}
		dir = parent
	}
}

func makeRegistryConfig(repoRoot string, dryRun bool, env cliEnv) (registry.Config, error) {
	cfg, err := registry.DefaultConfig(repoRoot)
	if err != nil {
		return registry.Config{}, err
	}
	cfg.DryRun = dryRun
	cfg.Stdout = env.stdout
	cfg.Stderr = env.stderr
	if env.binDir != "" {
		cfg.BinDir = env.binDir
	}
	if env.dataDir != "" {
		cfg.DataDir = env.dataDir
	}
	return cfg, nil
}

func selectTools(discovered []registry.ToolManifest, names []string) ([]registry.ToolManifest, error) {
	byName := make(map[string]registry.ToolManifest, len(discovered))
	for _, t := range discovered {
		byName[t.Name] = t
	}
	selected := make([]registry.ToolManifest, 0, len(names))
	seen := make(map[string]bool, len(names))
	for _, name := range names {
		t, ok := byName[name]
		if !ok {
			return nil, fmt.Errorf("unknown tool %q", name)
		}
		if !seen[name] {
			seen[name] = true
			selected = append(selected, t)
		}
	}
	return selected, nil
}

func cmdList(args []string, env cliEnv) int {
	var jsonOut bool
	var repoRootFlag string

	fs := newFlagSet("list", env, func() {
		fmt.Fprintln(env.stderr, "Usage: toolkit list [--json] [--repo-root <dir>]")
	})
	fs.BoolVar(&jsonOut, "json", false, "Output tool list as JSON")
	fs.StringVar(&repoRootFlag, "repo-root", "", "Path to toolkit repository root")

	if err := fs.Parse(args); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return 0
		}
		return 2
	}
	if fs.NArg() > 0 {
		fmt.Fprintf(env.stderr, "Error: list does not accept positional arguments (got %v)\n", fs.Args())
		return 2
	}

	repoRoot, err := resolveRepoRoot(repoRootFlag, env)
	if err != nil {
		fmt.Fprintf(env.stderr, "Error: %v\n", err)
		return 1
	}
	tools, err := registry.DiscoverTools(repoRoot)
	if err != nil {
		fmt.Fprintf(env.stderr, "Error: %v\n", err)
		return 1
	}
	cfg, err := makeRegistryConfig(repoRoot, false, env)
	if err != nil {
		fmt.Fprintf(env.stderr, "Error: %v\n", err)
		return 1
	}

	if jsonOut {
		type listEntry struct {
			registry.ToolManifest
			Installed bool `json:"installed"`
		}
		entries := make([]listEntry, 0, len(tools))
		for _, t := range tools {
			entries = append(entries, listEntry{
				ToolManifest: t,
				Installed:    registry.IsInstalled(cfg, t),
			})
		}
		enc := json.NewEncoder(env.stdout)
		enc.SetIndent("", "  ")
		if err := enc.Encode(entries); err != nil {
			fmt.Fprintf(env.stderr, "Error encoding JSON: %v\n", err)
			return 1
		}
		return 0
	}

	if len(tools) == 0 {
		fmt.Fprintln(env.stdout, "No tools discovered.")
		return 0
	}

	tw := tabwriter.NewWriter(env.stdout, 0, 2, 2, ' ', 0)
	fmt.Fprintln(tw, "NAME\tLANG\tSTATUS\tENTRYPOINTS\tDESCRIPTION")
	for _, t := range tools {
		status := "not installed"
		if registry.IsInstalled(cfg, t) {
			status = "installed"
		}
		fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%s\n", t.Name, t.Lang, status, strings.Join(t.Entrypoints, ","), t.Description)
	}
	_ = tw.Flush()
	return 0
}

func cmdInstall(args []string, env cliEnv) int {
	var dryRun bool
	var all bool
	var repoRootFlag string

	fs := newFlagSet("install", env, func() {
		fmt.Fprintln(env.stderr, "Usage: toolkit install [--dry-run] [--all] [--repo-root <dir>] [tool...]")
	})
	fs.BoolVar(&dryRun, "dry-run", false, "Preview installation actions without modifying disk")
	fs.BoolVar(&all, "all", false, "Install all discovered tools")
	fs.StringVar(&repoRootFlag, "repo-root", "", "Path to toolkit repository root")

	if err := fs.Parse(args); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return 0
		}
		return 2
	}

	if all && fs.NArg() > 0 {
		fmt.Fprintln(env.stderr, "Error: cannot combine --all with explicit tool names")
		return 2
	}
	if !all && fs.NArg() == 0 {
		fmt.Fprintln(env.stderr, "Error: specify one or more tool names or pass --all")
		fs.Usage()
		return 2
	}

	repoRoot, err := resolveRepoRoot(repoRootFlag, env)
	if err != nil {
		fmt.Fprintf(env.stderr, "Error: %v\n", err)
		return 1
	}
	discovered, err := registry.DiscoverTools(repoRoot)
	if err != nil {
		fmt.Fprintf(env.stderr, "Error: %v\n", err)
		return 1
	}

	targets := discovered
	if !all {
		targets, err = selectTools(discovered, fs.Args())
		if err != nil {
			fmt.Fprintf(env.stderr, "Error: %v\n", err)
			return 1
		}
	}

	cfg, err := makeRegistryConfig(repoRoot, dryRun, env)
	if err != nil {
		fmt.Fprintf(env.stderr, "Error: %v\n", err)
		return 1
	}

	for _, tool := range targets {
		if err := registry.InstallTool(cfg, tool); err != nil {
			fmt.Fprintf(env.stderr, "Error installing %s: %v\n", tool.Name, err)
			return 1
		}
		if !dryRun {
			fmt.Fprintf(env.stdout, "Installed %s (%s)\n", tool.Name, strings.Join(tool.Entrypoints, ", "))
		}
	}
	return 0
}

func cmdUninstall(args []string, env cliEnv) int {
	var dryRun bool
	var repoRootFlag string

	fs := newFlagSet("uninstall", env, func() {
		fmt.Fprintln(env.stderr, "Usage: toolkit uninstall [--dry-run] [--repo-root <dir>] <tool...>")
	})
	fs.BoolVar(&dryRun, "dry-run", false, "Preview uninstallation actions without modifying disk")
	fs.StringVar(&repoRootFlag, "repo-root", "", "Path to toolkit repository root")

	if err := fs.Parse(args); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return 0
		}
		return 2
	}

	if fs.NArg() == 0 {
		fmt.Fprintln(env.stderr, "Error: specify one or more tool names to uninstall")
		fs.Usage()
		return 2
	}

	repoRoot, err := resolveRepoRoot(repoRootFlag, env)
	if err != nil {
		fmt.Fprintf(env.stderr, "Error: %v\n", err)
		return 1
	}
	discovered, err := registry.DiscoverTools(repoRoot)
	if err != nil {
		fmt.Fprintf(env.stderr, "Error: %v\n", err)
		return 1
	}
	targets, err := selectTools(discovered, fs.Args())
	if err != nil {
		fmt.Fprintf(env.stderr, "Error: %v\n", err)
		return 1
	}

	cfg, err := makeRegistryConfig(repoRoot, dryRun, env)
	if err != nil {
		fmt.Fprintf(env.stderr, "Error: %v\n", err)
		return 1
	}

	for _, tool := range targets {
		if err := registry.UninstallTool(cfg, tool); err != nil {
			fmt.Fprintf(env.stderr, "Error uninstalling %s: %v\n", tool.Name, err)
			return 1
		}
		if !dryRun {
			fmt.Fprintf(env.stdout, "Uninstalled %s\n", tool.Name)
		}
	}
	return 0
}

func cmdDoctor(args []string, env cliEnv) int {
	var repoRootFlag string

	fs := newFlagSet("doctor", env, func() {
		fmt.Fprintln(env.stderr, "Usage: toolkit doctor [--repo-root <dir>] [tool...]")
	})
	fs.StringVar(&repoRootFlag, "repo-root", "", "Path to toolkit repository root")

	if err := fs.Parse(args); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return 0
		}
		return 2
	}

	repoRoot, err := resolveRepoRoot(repoRootFlag, env)
	if err != nil {
		fmt.Fprintf(env.stderr, "Error: %v\n", err)
		return 1
	}
	discovered, err := registry.DiscoverTools(repoRoot)
	if err != nil {
		fmt.Fprintf(env.stderr, "Error: %v\n", err)
		return 1
	}

	targets := discovered
	if fs.NArg() > 0 {
		targets, err = selectTools(discovered, fs.Args())
		if err != nil {
			fmt.Fprintf(env.stderr, "Error: %v\n", err)
			return 1
		}
	}

	if len(targets) == 0 {
		fmt.Fprintln(env.stdout, "No tools discovered.")
		return 0
	}

	hasErrors := false
	for _, tool := range targets {
		res := registry.DoctorTool(tool, env.lookPath)
		label := "OK"
		switch res.Status {
		case registry.DoctorMissingOptional:
			label = "WARN"
		case registry.DoctorMissingRequired:
			label = "FAIL"
			hasErrors = true
		}
		fmt.Fprintf(env.stdout, "[%s] %s (%s)\n", label, res.Tool, res.Lang)
		if len(res.MissingRuntime) > 0 {
			fmt.Fprintf(env.stdout, "  missing runtime: %s\n", strings.Join(res.MissingRuntime, ", "))
		}
		if len(res.MissingRequired) > 0 {
			fmt.Fprintf(env.stdout, "  missing required deps: %s\n", strings.Join(res.MissingRequired, ", "))
		}
		if len(res.MissingOptional) > 0 {
			fmt.Fprintf(env.stdout, "  missing optional deps: %s\n", strings.Join(res.MissingOptional, ", "))
		}
	}

	if hasErrors {
		return 1
	}
	return 0
}

func cmdUpdate(args []string, env cliEnv) int {
	var checkOnly bool
	var dryRun bool
	var repo string

	fs := newFlagSet("update", env, func() {
		fmt.Fprintln(env.stderr, "Usage: toolkit update [--check] [--dry-run] [--repo Cooper-Wallace/toolkit]")
	})
	fs.BoolVar(&checkOnly, "check", false, "Check for updates without downloading or installing")
	fs.BoolVar(&dryRun, "dry-run", false, "Preview update actions without modifying the binary")
	fs.StringVar(&repo, "repo", registry.DefaultUpdateRepo, "GitHub repository (owner/name)")

	if err := fs.Parse(args); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return 0
		}
		return 2
	}
	if fs.NArg() > 0 {
		fmt.Fprintf(env.stderr, "Error: update does not accept positional arguments (got %v)\n", fs.Args())
		return 2
	}

	info, err := registry.CheckUpdate(repo, Version, env.apiBaseURL, env.httpClient)
	if err != nil {
		fmt.Fprintf(env.stderr, "Error checking for updates: %v\n", err)
		return 1
	}

	if !info.UpdateAvailable {
		fmt.Fprintf(env.stdout, "toolkit is up to date (%s)\n", info.CurrentVersion)
		return 0
	}

	if checkOnly {
		fmt.Fprintf(env.stdout, "Update available: %s -> %s\n", info.CurrentVersion, info.LatestVersion)
		if info.HTMLURL != "" {
			fmt.Fprintf(env.stdout, "Release: %s\n", info.HTMLURL)
		}
		if info.AssetName != "" {
			fmt.Fprintf(env.stdout, "Asset: %s\n", info.AssetName)
		}
		return 0
	}

	exePath, err := env.exePath()
	if err != nil {
		fmt.Fprintf(env.stderr, "Error resolving current executable: %v\n", err)
		return 1
	}

	if dryRun {
		fmt.Fprintf(env.stdout, "[dry-run] update %s -> %s\n", info.CurrentVersion, info.LatestVersion)
		fmt.Fprintf(env.stdout, "[dry-run] download checksums from %s\n", info.ChecksumURL)
		fmt.Fprintf(env.stdout, "[dry-run] download %s from %s and verify SHA-256\n", info.AssetName, info.AssetURL)
		fmt.Fprintf(env.stdout, "[dry-run] replace executable %s\n", exePath)
		return 0
	}

	binBytes, err := registry.DownloadAndVerifyUpdate(info, env.httpClient)
	if err != nil {
		fmt.Fprintf(env.stderr, "Error downloading update: %v\n", err)
		return 1
	}
	if err := registry.ReplaceExecutable(exePath, binBytes); err != nil {
		fmt.Fprintf(env.stderr, "Error applying update: %v\n", err)
		return 1
	}

	fmt.Fprintf(env.stdout, "Updated toolkit from %s to %s\n", info.CurrentVersion, info.LatestVersion)
	return 0
}
