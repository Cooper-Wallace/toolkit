"""Tests for smart filename classification and subject-based rename planning."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from toolkit.media_dedup.naming import (
    FilenameKind,
    classify_filename,
    is_authentic_filename,
    plan_renames,
    slugify_subject,
)


def test_slugify_subject() -> None:
    assert slugify_subject("Angel") == "angel"
    assert slugify_subject("My Vacation 2026!") == "my-vacation-2026"
    assert slugify_subject("   ") == "media"
    assert slugify_subject("Café_Shoot#1") == "cafe-shoot-1"


@pytest.mark.parametrize(
    "filename",
    [
        "angel_beach_shoot_01.jpg",
        "sunset-over-kyoto.png",
        "AngelPortrait.webp",
        "SummerBeach2024.jpg",
    ],
)
def test_classify_authentic_filenames(filename: str) -> None:
    kind, _ = classify_filename(filename, subject="angel")
    assert kind == FilenameKind.AUTHENTIC
    assert is_authentic_filename(filename, subject="angel") is True


@pytest.mark.parametrize(
    "filename",
    [
        "2024-05-12_14-30-00.jpg",
        "IMG_20240512_143000.jpg",
        "PXL_20240512_143000123.jpg",
        "Screenshot_2024-05-12-14-30-00.png",
        "WhatsApp Image 2024-05-12 at 14.30.00.jpeg",
        "1698765432123.jpg",
        "1698765432 (1).png",
    ],
)
def test_classify_download_date_filenames(filename: str) -> None:
    kind, _ = classify_filename(filename, subject="angel")
    assert kind == FilenameKind.DOWNLOAD_DATE
    assert is_authentic_filename(filename, subject="angel") is False


@pytest.mark.parametrize(
    "filename",
    [
        "0001.jpg",
        "IMG_0042.jpg",
        "DSC_0123.jpg",
        "download (1).jpg",
        "image.png",
        "untitled.webp",
    ],
)
def test_classify_generic_filenames(filename: str) -> None:
    kind, _ = classify_filename(filename, subject="angel")
    assert kind == FilenameKind.GENERIC
    assert is_authentic_filename(filename, subject="angel") is False


@pytest.mark.parametrize(
    "filename",
    [
        "550e8400-e29b-41d4-a716-446655440000.jpg",
        "d41d8cd98f00b204e9800998ecf8427e.png",
        "Fk3a9bZXEAAl2qR.jpg",
    ],
)
def test_classify_hash_or_id_filenames(filename: str) -> None:
    kind, _ = classify_filename(filename, subject="angel")
    assert kind == FilenameKind.HASH_OR_ID
    assert is_authentic_filename(filename, subject="angel") is False


@pytest.mark.parametrize("filename", ["angel-0.jpg", "Angel-12.png"])
def test_classify_already_normalized_filenames(filename: str) -> None:
    kind, _ = classify_filename(filename, subject="angel")
    assert kind == FilenameKind.ALREADY_NORMALIZED
    assert is_authentic_filename(filename, subject="angel") is False


def test_plan_renames_collision_free_and_idempotent(tmp_path: Path) -> None:
    files_spec = [
        ("angel-0.jpg", 100),
        ("angel_beach_shoot_01.jpg", 101),
        ("2024-05-12_14-30-00.jpg", 200),
        ("IMG_0042.png", 300),
        ("550e8400-e29b-41d4-a716-446655440000.webp", 400),
    ]
    paths: list[Path] = []
    for name, mtime in files_spec:
        p = tmp_path / name
        p.write_bytes(b"x")
        os.utime(p, (mtime, mtime))
        paths.append(p)

    plan = plan_renames(paths, subject="Angel")
    assert [(item.source.name, item.target.name) for item in plan] == [
        ("2024-05-12_14-30-00.jpg", "angel-1.jpg"),
        ("IMG_0042.png", "angel-2.png"),
        ("550e8400-e29b-41d4-a716-446655440000.webp", "angel-3.webp"),
    ]

    # Respect include_generic=False and include_hashes=False
    plan_dates_only = plan_renames(
        paths, subject="Angel", include_generic=False, include_hashes=False
    )
    assert [(item.source.name, item.target.name) for item in plan_dates_only] == [
        ("2024-05-12_14-30-00.jpg", "angel-1.jpg"),
    ]

    # Apply renames on disk and verify re-running plan_renames is idempotent
    for item in plan:
        item.source.rename(item.target)

    updated_paths = sorted(tmp_path.iterdir())
    assert plan_renames(updated_paths, subject="Angel") == []
