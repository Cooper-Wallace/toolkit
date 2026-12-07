"""End-to-end tests for the media_dedup orchestration engine."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image, ImageDraw

from toolkit.media_dedup.engine import CleanOptions, clean_directory
from toolkit.media_dedup.models import DuplicateAction, DuplicateReason


def _make_scene_exact(width: int = 240, height: int = 180) -> Image.Image:
    """Scene 1: diagonal bright gradient with dark top-left block and light lower circle."""
    img = Image.new("RGB", (width, height))
    pixels = img.load()
    assert pixels is not None
    for y in range(height):
        for x in range(width):
            pixels[x, y] = (
                (x * 255) // max(1, width - 1),
                (y * 255) // max(1, height - 1),
                200,
            )
    draw = ImageDraw.Draw(img)
    draw.rectangle([10, 10, width // 3, height // 3], fill=(20, 20, 40))
    draw.ellipse([width // 2, height // 2, width - 15, height - 15], fill=(250, 230, 60))
    return img


def _make_scene_perceptual(width: int = 320, height: int = 240) -> Image.Image:
    """Scene 2: vertical dark-to-light bands with central horizontal bar."""
    img = Image.new("RGB", (width, height))
    pixels = img.load()
    assert pixels is not None
    for y in range(height):
        for x in range(width):
            val = 230 if (x // 40) % 2 == 0 else 30
            pixels[x, y] = (val, (val + 60) % 256, 255 - val)
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, height // 3, width, (2 * height) // 3], fill=(200, 40, 120))
    return img


def _make_scene_watermark(width: int = 320, height: int = 240) -> Image.Image:
    """Scene 3: smooth horizontal sunset gradient with large central dark diamond."""
    img = Image.new("RGB", (width, height))
    pixels = img.load()
    assert pixels is not None
    for y in range(height):
        lum = 240 - (y * 200) // max(1, height - 1)
        for x in range(width):
            pixels[x, y] = (lum, (lum * 3) // 4, 80 + (x * 120) // max(1, width - 1))
    draw = ImageDraw.Draw(img)
    draw.polygon(
        [
            (width // 2, height // 5),
            ((3 * width) // 4, height // 2),
            (width // 2, (4 * height) // 5),
            (width // 4, height // 2),
        ],
        fill=(25, 25, 65),
    )
    return img


def _make_scene_crop(width: int = 400, height: int = 300) -> Image.Image:
    """Scene 4: multi-quadrant richly textured composition for sub-crop detection."""
    img = Image.new("RGB", (width, height))
    pixels = img.load()
    assert pixels is not None
    for y in range(height):
        for x in range(width):
            r = 250 - (x * 200) // max(1, width - 1)
            g = (y * 220) // max(1, height - 1)
            b = ((x * 2 + y * 3) % 180) + 40
            pixels[x, y] = (r, g, b)
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, 160, 150], fill=(30, 190, 90), outline=(10, 10, 10), width=3)
    draw.ellipse([210, 60, 350, 210], fill=(240, 190, 30), outline=(40, 20, 20), width=3)
    draw.polygon([(70, 260), (190, 160), (280, 270)], fill=(45, 75, 215))
    return img


def _populate_angel_suite(angel_dir: Path) -> dict[str, Path]:
    angel_dir.mkdir(parents=True, exist_ok=True)

    # 1. Exact duplicate: authentic filename vs download-date filename
    exact_auth = angel_dir / "sunset_scene_authentic.png"
    exact_dup = angel_dir / "2024-05-12_14-30-00.png"
    _make_scene_exact().save(exact_auth, format="PNG")
    exact_dup.write_bytes(exact_auth.read_bytes())

    # 2. Perceptual duplicate: high-res PNG (generic name) vs low-res JPEG (download-date)
    perc_hi = angel_dir / "IMG_0042.png"
    perc_lo = angel_dir / "PXL_20240512_143000123.jpg"
    perc_img = _make_scene_perceptual(320, 240)
    perc_img.save(perc_hi, format="PNG")
    perc_img.resize((160, 120), Image.Resampling.LANCZOS).save(perc_lo, format="JPEG", quality=80)
    os.utime(perc_hi, (1000, 1000))

    # 3. Watermark variant: clean original (authentic) vs watermarked copy (UUID)
    wm_clean = angel_dir / "clean_portrait.png"
    wm_dirty = angel_dir / "550e8400-e29b-41d4-a716-446655440000.png"
    wm_img = _make_scene_watermark(320, 240)
    wm_img.save(wm_clean, format="PNG")
    watermarked = wm_img.copy()
    draw = ImageDraw.Draw(watermarked)
    draw.rectangle([235, 198, 314, 234], fill=(255, 255, 255), outline=(0, 0, 0), width=2)
    for offset in range(242, 310, 8):
        draw.line([(offset, 204), (offset, 228)], fill=(0, 0, 0), width=2)
    watermarked.save(wm_dirty, format="PNG")

    # 4. Crop variant: full-frame master (download-date) vs 65% sub-crop (generic)
    crop_full = angel_dir / "2024-05-13_09-00-00.png"
    crop_sub = angel_dir / "0001.png"
    full_img = _make_scene_crop(400, 300)
    full_img.save(crop_full, format="PNG")
    full_img.crop((40, 30, 40 + 260, 30 + 195)).save(crop_sub, format="PNG")
    os.utime(crop_full, (2000, 2000))

    return {
        "exact_auth": exact_auth,
        "exact_dup": exact_dup,
        "perc_hi": perc_hi,
        "perc_lo": perc_lo,
        "wm_clean": wm_clean,
        "wm_dirty": wm_dirty,
        "crop_full": crop_full,
        "crop_sub": crop_sub,
    }


def test_engine_end_to_end_dry_run_apply_quarantine_and_idempotent(tmp_path: Path) -> None:
    angel_dir = tmp_path / "Angel"
    files = _populate_angel_suite(angel_dir)
    initial_names = sorted(p.name for p in angel_dir.iterdir())

    # 1. Dry-run preview must not modify anything on disk
    dry_report = clean_directory(CleanOptions(target_dir=angel_dir, apply=False))
    assert dry_report.applied is False
    assert dry_report.scanned_images == 8
    assert dry_report.scanned_videos == 0
    assert len(dry_report.duplicate_groups) == 4
    assert dry_report.bytes_reclaimable > 0

    keepers_by_reason = {
        group.duplicates[0].reason: group.keeper.path.name
        for group in dry_report.duplicate_groups
    }
    assert keepers_by_reason[DuplicateReason.EXACT_HASH] == "sunset_scene_authentic.png"
    assert keepers_by_reason[DuplicateReason.PERCEPTUAL_MATCH] == "IMG_0042.png"
    assert keepers_by_reason[DuplicateReason.WATERMARK_VARIANT] == "clean_portrait.png"
    assert keepers_by_reason[DuplicateReason.CROP_VARIANT] == "2024-05-13_09-00-00.png"

    assert [(r.source.name, r.target.name) for r in dry_report.renames] == [
        ("IMG_0042.png", "angel-0.png"),
        ("2024-05-13_09-00-00.png", "angel-1.png"),
    ]
    assert sorted(p.name for p in angel_dir.iterdir()) == initial_names
    assert not (angel_dir / ".dedup-quarantine").exists()

    # 2. Apply with QUARANTINE moves duplicates, writes manifest.json, and renames survivors
    apply_report = clean_directory(
        CleanOptions(target_dir=angel_dir, apply=True, action=DuplicateAction.QUARANTINE)
    )
    assert apply_report.applied is True
    assert len(apply_report.duplicate_groups) == 4
    assert [(r.source.name, r.target.name) for r in apply_report.renames] == [
        ("IMG_0042.png", "angel-0.png"),
        ("2024-05-13_09-00-00.png", "angel-1.png"),
    ]

    quarantine_dir = angel_dir / ".dedup-quarantine"
    manifest_path = quarantine_dir / "manifest.json"
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert len(manifest) == 4
    quarantined_originals = {Path(entry["original_path"]).name for entry in manifest}
    assert quarantined_originals == {
        files["exact_dup"].name,
        files["perc_lo"].name,
        files["wm_dirty"].name,
        files["crop_sub"].name,
    }
    for entry in manifest:
        assert Path(entry["quarantined_path"]).is_file()

    remaining_files = sorted(p.name for p in angel_dir.iterdir() if p.is_file())
    assert remaining_files == [
        "angel-0.png",
        "angel-1.png",
        "clean_portrait.png",
        "sunset_scene_authentic.png",
    ]

    # 3. Re-running a second time is completely idempotent (0 duplicates, 0 renames)
    rerun_report = clean_directory(CleanOptions(target_dir=angel_dir, apply=True))
    assert rerun_report.scanned_images == 4
    assert rerun_report.duplicate_groups == []
    assert rerun_report.renames == []
    assert rerun_report.bytes_reclaimable == 0


def test_engine_trash_fallback_when_gio_unavailable(tmp_path: Path) -> None:
    folder = tmp_path / "TrashTest"
    folder.mkdir()
    a = folder / "keeper_authentic.png"
    b = folder / "2024-01-01_12-00-00.png"
    _make_scene_exact().save(a, format="PNG")
    b.write_bytes(a.read_bytes())

    with patch("toolkit.media_dedup.engine.shutil.which", return_value=None):
        report = clean_directory(
            CleanOptions(
                target_dir=folder,
                apply=True,
                action=DuplicateAction.TRASH,
                rename=False,
            )
        )

    assert report.applied is True
    assert len(report.duplicate_groups) == 1
    assert any("gio command not found" in w for w in report.warnings)
    assert not b.exists()
    assert a.exists()
    assert (folder / ".dedup-quarantine" / b.name).is_file()
    assert (folder / ".dedup-quarantine" / "manifest.json").is_file()


def test_engine_delete_action(tmp_path: Path) -> None:
    folder = tmp_path / "DeleteTest"
    folder.mkdir()
    a = folder / "keeper_authentic.png"
    b = folder / "2024-01-01_12-00-00.png"
    _make_scene_exact().save(a, format="PNG")
    b.write_bytes(a.read_bytes())

    report = clean_directory(
        CleanOptions(
            target_dir=folder,
            apply=True,
            action=DuplicateAction.DELETE,
            rename=False,
        )
    )

    assert report.applied is True
    assert len(report.duplicate_groups) == 1
    assert a.exists()
    assert not b.exists()
    assert not (folder / ".dedup-quarantine").exists()


def test_engine_guarded_failures_and_safe_degrades(tmp_path: Path) -> None:
    # Non-existent directory raises FileNotFoundError
    with pytest.raises(FileNotFoundError):
        clean_directory(CleanOptions(target_dir=tmp_path / "missing"))

    # File path raises NotADirectoryError
    plain_file = tmp_path / "not_a_dir.txt"
    plain_file.write_text("hello", encoding="utf-8")
    with pytest.raises(NotADirectoryError):
        clean_directory(CleanOptions(target_dir=plain_file))

    # Corrupt image emits warning without crashing; missing ffmpeg still completes exact video dedup
    folder = tmp_path / "Guarded"
    folder.mkdir()
    corrupt_img = folder / "broken_image.jpg"
    corrupt_img.write_bytes(b"corrupt-bytes")
    notes_file = folder / "notes.txt"
    notes_file.write_text("ignored non-media", encoding="utf-8")

    vid_a = folder / "authentic_video.mp4"
    vid_b = folder / "2024-05-12_14-30-00.mp4"
    payload = b"synthetic-identical-video-bytes" * 20
    vid_a.write_bytes(payload)
    vid_b.write_bytes(payload)
    # Add a second distinct video so _dedup_videos reaches the ffmpeg/ffprobe check
    vid_c = folder / "another_clip.mp4"
    vid_c.write_bytes(b"different-video-bytes" * 20)

    with (
        patch("toolkit.media_dedup.engine.ffmpeg_available", return_value=False),
        patch("toolkit.media_dedup.engine.ffprobe_available", return_value=False),
    ):
        report = clean_directory(
            CleanOptions(target_dir=folder, apply=False, rename=False)
        )

    assert report.scanned_images == 1
    assert report.scanned_videos == 3
    assert report.skipped_files == 1
    assert any("Could not decode image" in w for w in report.warnings)
    assert any("ffmpeg/ffprobe not found" in w for w in report.warnings)
    assert len(report.duplicate_groups) == 1
    assert report.duplicate_groups[0].keeper.path == vid_a
    assert report.duplicate_groups[0].duplicates[0].media.path == vid_b
    assert report.duplicate_groups[0].duplicates[0].reason == DuplicateReason.EXACT_HASH
