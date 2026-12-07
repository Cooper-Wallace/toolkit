"""Rich CLI entry point for media-dedup."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from toolkit.media_dedup.engine import CleanOptions, clean_directory
from toolkit.media_dedup.models import CleanReport, DuplicateAction, MediaFile


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for media-dedup."""
    parser = argparse.ArgumentParser(
        prog="media-dedup",
        description=(
            "Deduplicate images and videos using exact hashes, perceptual dHash, "
            "watermark/crop detection, and smart subject-based renaming."
        ),
    )
    parser.add_argument(
        "target",
        type=Path,
        help="Path to the directory to scan and clean.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Execute duplicate actions and renames (default is dry-run preview).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview planned actions without modifying files (overrides --apply).",
    )
    parser.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        help="Scan subdirectories recursively.",
    )
    parser.add_argument(
        "--subject",
        type=str,
        default=None,
        help="Override inferred parent-folder subject for renaming.",
    )

    rename_group = parser.add_mutually_exclusive_group()
    rename_group.add_argument(
        "--no-rename",
        action="store_true",
        help="Skip smart filename renaming; deduplicate only.",
    )
    rename_group.add_argument(
        "--rename-only",
        action="store_true",
        help="Skip deduplication; run smart filename renaming only.",
    )

    parser.add_argument(
        "--keep-generic",
        action="store_true",
        help="Do not rename generic camera or browser filenames.",
    )
    parser.add_argument(
        "--keep-hashes",
        action="store_true",
        help="Do not rename hash or opaque platform ID filenames.",
    )
    parser.add_argument(
        "--quarantine-dir",
        type=Path,
        default=None,
        help="Custom directory for quarantined duplicates.",
    )

    action_group = parser.add_mutually_exclusive_group()
    action_group.add_argument(
        "--trash",
        action="store_true",
        help="Move duplicates to system Trash instead of quarantine.",
    )
    action_group.add_argument(
        "--delete",
        action="store_true",
        help="Permanently delete duplicates instead of quarantine.",
    )

    parser.add_argument(
        "--dhash-threshold",
        type=int,
        default=8,
        help="Maximum dHash Hamming distance for perceptual image matches (default: 8).",
    )
    parser.add_argument(
        "--no-crop-check",
        action="store_true",
        help="Disable geometric sub-crop detection.",
    )
    parser.add_argument(
        "--no-watermark-check",
        action="store_true",
        help="Disable watermark variant detection.",
    )
    parser.add_argument(
        "--no-video-visual",
        action="store_true",
        help="Skip ffmpeg/ffprobe visual video deduplication (exact hash only).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Emit machine-readable JSON report to stdout.",
    )
    return parser


def _format_size(num_bytes: int) -> str:
    """Format byte count into a concise human-readable string."""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def _format_media_meta(media: MediaFile) -> str:
    """Format resolution and byte size for display in the duplicates table."""
    res = f"{media.width}x{media.height}" if media.width > 0 and media.height > 0 else "unknown"
    return f"{res} ({_format_size(media.size_bytes)})"


def _render_report(report: CleanReport, target_dir: Path, console: Console) -> None:
    """Render a Rich summary, duplicate table, rename table, and warnings."""
    total_duplicates = sum(len(group.duplicates) for group in report.duplicate_groups)
    reclaim_mb = report.bytes_reclaimable / (1024 * 1024)
    mode_badge = (
        "[bold green]APPLIED[/bold green]"
        if report.applied
        else "[bold yellow]DRY RUN[/bold yellow]"
    )
    rename_label = "Applied renames" if report.applied else "Planned renames"

    summary_lines = [
        f"Mode: {mode_badge}  |  Action: [bold]{report.action_mode.value}[/bold]",
        (
            f"Scanned: [cyan]{report.scanned_images}[/cyan] images, "
            f"[cyan]{report.scanned_videos}[/cyan] videos "
            f"([dim]{report.skipped_files} non-media skipped[/dim])"
        ),
        (
            f"Duplicates: [magenta]{len(report.duplicate_groups)}[/magenta] groups, "
            f"[magenta]{total_duplicates}[/magenta] files "
            f"([bold]{reclaim_mb:.2f} MB[/bold] reclaimable)"
        ),
        f"{rename_label}: [cyan]{len(report.renames)}[/cyan]",
    ]
    if report.quarantine_dir is not None:
        summary_lines.append(f"Quarantine dir: [dim]{report.quarantine_dir}[/dim]")

    console.print(
        Panel(
            "\n".join(summary_lines),
            title=f"media-dedup: {target_dir}",
            border_style="green" if report.applied else "cyan",
        )
    )

    if report.duplicate_groups:
        dup_table = Table(title="Duplicate Groups", show_lines=False)
        dup_table.add_column("Keeper", style="green", overflow="fold")
        dup_table.add_column("Duplicate", style="red", overflow="fold")
        dup_table.add_column("Reason", style="yellow")
        dup_table.add_column("Resolution / Size", style="dim")

        for group in report.duplicate_groups:
            keeper_rel = _display_rel(group.keeper.path, target_dir)
            keeper_meta = _format_media_meta(group.keeper)
            for idx, member in enumerate(group.duplicates):
                dup_rel = _display_rel(member.media.path, target_dir)
                dup_meta = _format_media_meta(member.media)
                reason_text = member.reason.value
                if member.distance is not None:
                    reason_text = f"{reason_text} (d={member.distance})"
                delta = group.keeper.size_bytes - member.media.size_bytes
                delta_str = f"+{_format_size(delta)}" if delta >= 0 else f"-{_format_size(-delta)}"
                dup_table.add_row(
                    keeper_rel if idx == 0 else "↳",
                    dup_rel,
                    reason_text,
                    f"{keeper_meta} vs {dup_meta} [{delta_str}]",
                )
        console.print(dup_table)

    if report.renames:
        rename_table = Table(title="Rename Plan" if not report.applied else "Applied Renames")
        rename_table.add_column("Original Name", style="yellow", overflow="fold")
        rename_table.add_column("New Name", style="green", overflow="fold")
        rename_table.add_column("Classification", style="cyan")
        rename_table.add_column("Reason", style="dim", overflow="fold")

        for rename in report.renames:
            rename_table.add_row(
                _display_rel(rename.source, target_dir),
                _display_rel(rename.target, target_dir),
                rename.original_kind,
                rename.reason,
            )
        console.print(rename_table)

    if report.warnings:
        warning_text = Text("\n".join(f"• {w}" for w in report.warnings), style="yellow")
        console.print(Panel(warning_text, title="Warnings", border_style="yellow"))

    if not report.applied:
        console.print(
            "[dim]Dry run complete. Re-run with --apply to execute these changes.[/dim]"
        )


def _display_rel(path: Path, root: Path) -> str:
    """Return path relative to root when possible, otherwise full path string."""
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def _build_options(args: argparse.Namespace) -> CleanOptions:
    """Translate parsed CLI arguments into CleanOptions."""
    if args.trash:
        action = DuplicateAction.TRASH
    elif args.delete:
        action = DuplicateAction.DELETE
    else:
        action = DuplicateAction.QUARANTINE

    apply = bool(args.apply and not args.dry_run)

    return CleanOptions(
        target_dir=args.target,
        apply=apply,
        recursive=bool(args.recursive),
        action=action,
        quarantine_dir=args.quarantine_dir,
        dhash_threshold=int(args.dhash_threshold),
        check_crops=not bool(args.no_crop_check),
        check_watermarks=not bool(args.no_watermark_check),
        check_videos=not bool(args.no_video_visual),
        rename=not bool(args.no_rename),
        rename_only=bool(args.rename_only),
        subject=args.subject,
        include_generic_renames=not bool(args.keep_generic),
        include_hash_renames=not bool(args.keep_hashes),
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI arguments, execute media deduplication, and render output."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.dhash_threshold < 0:
        parser.error("--dhash-threshold must be >= 0")

    err_console = Console(stderr=True)
    out_console = Console()

    options = _build_options(args)
    try:
        report = clean_directory(options)
    except (FileNotFoundError, NotADirectoryError, ValueError) as exc:
        err_console.print(f"[bold red]Error:[/bold red] {exc}")
        return 2
    except Exception as exc:
        err_console.print(f"[bold red]Unexpected error:[/bold red] {exc}")
        return 1

    if args.json_output:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        _render_report(report, options.target_dir, out_console)

    return 0


if __name__ == "__main__":
    sys.exit(main())
