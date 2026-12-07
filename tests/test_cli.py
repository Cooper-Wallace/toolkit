"""Tests for top-level toolkit CLI and media-dedup CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from toolkit.cli import main as toolkit_main
from toolkit.media_dedup.cli import main as media_dedup_main


def _write_png(path: Path, color: tuple[int, int, int] = (80, 120, 200)) -> None:
    Image.new("RGB", (64, 64), color=color).save(path, format="PNG")


def test_toolkit_cli_help_and_dispatch(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        toolkit_main(["--help"])
    assert exc_info.value.code == 0
    captured = capsys.readouterr()
    assert "media-dedup" in captured.out

    with pytest.raises(SystemExit) as sub_exc:
        toolkit_main(["media-dedup", "--help"])
    assert sub_exc.value.code == 0
    sub_captured = capsys.readouterr()
    assert "Deduplicate images and videos" in sub_captured.out

    assert toolkit_main([]) == 0


def test_media_dedup_cli_dry_run_leaves_files_untouched(tmp_path: Path) -> None:
    folder = tmp_path / "DryRun"
    folder.mkdir()
    a = folder / "authentic_shot.png"
    b = folder / "2024-05-12_14-30-00.png"
    _write_png(a)
    b.write_bytes(a.read_bytes())

    exit_code = media_dedup_main([str(folder)])
    assert exit_code == 0
    assert a.exists()
    assert b.exists()
    assert not (folder / ".dedup-quarantine").exists()


def test_media_dedup_cli_json_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "JsonTest"
    folder.mkdir()
    a = folder / "authentic_shot.png"
    b = folder / "IMG_0001.png"
    _write_png(a)
    b.write_bytes(a.read_bytes())

    exit_code = media_dedup_main([str(folder), "--json"])
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)

    expected_keys = {
        "scanned_images",
        "scanned_videos",
        "skipped_files",
        "warnings",
        "duplicate_groups",
        "renames",
        "bytes_reclaimable",
        "applied",
        "action_mode",
        "quarantine_dir",
    }
    assert set(payload.keys()) == expected_keys
    assert payload["scanned_images"] == 2
    assert payload["applied"] is False
    assert payload["action_mode"] == "quarantine"
    assert len(payload["duplicate_groups"]) == 1
    assert payload["duplicate_groups"][0]["keeper"]["path"] == str(a)


def test_media_dedup_cli_apply_with_dry_run_override_stays_dry_run(tmp_path: Path) -> None:
    folder = tmp_path / "Override"
    folder.mkdir()
    a = folder / "authentic_shot.png"
    b = folder / "2024-05-12_14-30-00.png"
    _write_png(a)
    b.write_bytes(a.read_bytes())

    exit_code = media_dedup_main([str(folder), "--apply", "--dry-run"])
    assert exit_code == 0
    assert a.exists()
    assert b.exists()
    assert not (folder / ".dedup-quarantine").exists()


def test_media_dedup_cli_apply_with_custom_subject(tmp_path: Path) -> None:
    folder = tmp_path / "OriginalFolder"
    folder.mkdir()
    dup_a = folder / "2024-05-12_14-30-00.png"
    dup_b = folder / "IMG_0042.png"
    _write_png(dup_a)
    dup_b.write_bytes(dup_a.read_bytes())

    exit_code = media_dedup_main([str(folder), "--apply", "--subject", "custom-name"])
    assert exit_code == 0
    assert (folder / "custom-name-0.png").is_file()
    assert (folder / ".dedup-quarantine" / "manifest.json").is_file()
    assert not dup_a.exists()
    assert not dup_b.exists()


def test_media_dedup_cli_nonexistent_directory_returns_exit_code_2(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist"
    assert media_dedup_main([str(missing)]) == 2
