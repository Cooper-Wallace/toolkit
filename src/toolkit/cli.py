"""Top-level CLI dispatcher for toolkit utilities."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from toolkit import __version__

AVAILABLE_TOOLS: dict[str, str] = {
    "media-dedup": "Deduplicate images and videos with quality ranking and safe quarantine.",
}


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level toolkit argument parser."""
    tool_lines = "\n".join(f"  {name:<14} {desc}" for name, desc in AVAILABLE_TOOLS.items())
    parser = argparse.ArgumentParser(
        prog="toolkit",
        description="Personal developer and quality-of-life CLI utilities.",
        epilog=f"available tools:\n{tool_lines}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "tool",
        nargs="?",
        choices=sorted(AVAILABLE_TOOLS),
        help="Tool subcommand to execute.",
    )
    parser.add_argument(
        "tool_args",
        nargs=argparse.REMAINDER,
        help="Arguments forwarded directly to the selected tool.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse top-level arguments and dispatch to the selected tool CLI."""
    parser = build_parser()
    args, unknown = parser.parse_known_args(list(argv) if argv is not None else None)

    if args.tool is None:
        if unknown:
            parser.error(f"unrecognized arguments: {' '.join(unknown)}")
        parser.print_help()
        return 0

    remaining_args = [*unknown, *args.tool_args]

    if args.tool == "media-dedup":
        from toolkit.media_dedup.cli import main as media_dedup_main

        result = media_dedup_main(remaining_args)
        return 0 if result is None else int(result)

    parser.error(f"unknown tool: {args.tool}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
