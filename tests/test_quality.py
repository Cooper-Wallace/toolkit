"""Tests for media quality ranking and keeper selection."""

from __future__ import annotations

from pathlib import Path

from toolkit.media_dedup.models import MediaFile, MediaType
from toolkit.media_dedup.quality import (
    image_quality_key,
    rank_group,
    select_better_media,
    video_quality_key,
)


def _img(
    name: str,
    width: int = 1920,
    height: int = 1080,
    size_bytes: int = 100_000,
    format_name: str = "",
    authentic: bool = False,
) -> MediaFile:
    return MediaFile(
        path=Path("/tmp/media") / name,
        media_type=MediaType.IMAGE,
        size_bytes=size_bytes,
        mtime=1_700_000_000.0,
        width=width,
        height=height,
        format_name=format_name,
        has_authentic_name=authentic,
    )


def _vid(
    name: str,
    width: int = 1920,
    height: int = 1080,
    bit_rate: int = 5_000_000,
    duration: float = 10.0,
    size_bytes: int = 5_000_000,
    authentic: bool = False,
) -> MediaFile:
    return MediaFile(
        path=Path("/tmp/media") / name,
        media_type=MediaType.VIDEO,
        size_bytes=size_bytes,
        mtime=1_700_000_000.0,
        width=width,
        height=height,
        bit_rate=bit_rate,
        duration=duration,
        has_authentic_name=authentic,
    )


def test_image_quality_key_and_rank_group() -> None:
    low_res_png = _img("a_low.png", width=800, height=600, size_bytes=900_000, authentic=True)
    high_res_jpg_small = _img("z_high.jpg", width=1920, height=1080, size_bytes=120_000)
    high_res_jpg_large = _img("b_high.jpg", width=1920, height=1080, size_bytes=450_000)
    high_res_png_unauth = _img("y_high.png", width=1920, height=1080, size_bytes=300_000)
    high_res_png_auth = _img(
        "m_high_auth.png", width=1920, height=1080, size_bytes=300_000, authentic=True
    )
    high_res_png_auth_tie = _img(
        "a_high_auth.png", width=1920, height=1080, size_bytes=300_000, authentic=True
    )

    assert image_quality_key(high_res_jpg_small) > image_quality_key(low_res_png)
    assert image_quality_key(high_res_png_unauth) > image_quality_key(high_res_jpg_large)
    assert image_quality_key(high_res_jpg_large) > image_quality_key(high_res_jpg_small)
    assert image_quality_key(high_res_png_auth) > image_quality_key(high_res_png_unauth)

    ranked = rank_group(
        [
            low_res_png,
            high_res_jpg_small,
            high_res_jpg_large,
            high_res_png_unauth,
            high_res_png_auth,
            high_res_png_auth_tie,
        ]
    )
    assert [m.path.name for m in ranked] == [
        "a_high_auth.png",
        "m_high_auth.png",
        "y_high.png",
        "b_high.jpg",
        "z_high.jpg",
        "a_low.png",
    ]


def test_image_quality_format_fallback_via_format_name() -> None:
    png_by_fmt = _img("weird.bin", width=100, height=100, size_bytes=100, format_name="PNG")
    jpg_by_fmt = _img("weird2.bin", width=100, height=100, size_bytes=100, format_name="JPEG")
    unknown_fmt = _img("weird3.bin", width=100, height=100, size_bytes=100, format_name="")

    assert image_quality_key(png_by_fmt) > image_quality_key(jpg_by_fmt)
    assert image_quality_key(jpg_by_fmt) > image_quality_key(unknown_fmt)


def test_video_quality_key_ordering() -> None:
    v_720 = _vid("720p.mp4", width=1280, height=720, bit_rate=9_000_000, duration=60.0)
    v_1080_low_br = _vid("1080_low.mp4", width=1920, height=1080, bit_rate=2_000_000, duration=10.0)
    v_1080_high_br = _vid(
        "1080_high.mp4", width=1920, height=1080, bit_rate=6_000_000, duration=10.0
    )
    v_1080_longer = _vid(
        "1080_longer.mp4", width=1920, height=1080, bit_rate=6_000_000, duration=12.5
    )
    v_1080_bigger = _vid(
        "1080_bigger.mp4",
        width=1920,
        height=1080,
        bit_rate=6_000_000,
        duration=12.5,
        size_bytes=8_000_000,
    )
    v_1080_auth = _vid(
        "1080_auth.mp4",
        width=1920,
        height=1080,
        bit_rate=6_000_000,
        duration=12.5,
        size_bytes=8_000_000,
        authentic=True,
    )

    assert video_quality_key(v_1080_low_br) > video_quality_key(v_720)
    assert video_quality_key(v_1080_high_br) > video_quality_key(v_1080_low_br)
    assert video_quality_key(v_1080_longer) > video_quality_key(v_1080_high_br)
    assert video_quality_key(v_1080_bigger) > video_quality_key(v_1080_longer)
    assert video_quality_key(v_1080_auth) > video_quality_key(v_1080_bigger)


def test_select_better_media_prefer_flags_and_tie_break() -> None:
    worse = _img("a_small.jpg", width=640, height=480, size_bytes=10_000)
    better = _img("z_large.png", width=1920, height=1080, size_bytes=500_000)

    # prefer_a overrides quality comparison
    assert select_better_media(worse, better, prefer_a=True) == (worse, better)
    assert select_better_media(better, worse, prefer_a=False) == (worse, better)

    # prefer_a=None uses quality comparison
    assert select_better_media(worse, better, prefer_a=None) == (better, worse)
    assert select_better_media(better, worse, prefer_a=None) == (better, worse)

    # Exact quality tie falls back deterministically to lexicographically smaller path
    tie_a = _img("alpha.png", width=1000, height=1000, size_bytes=50_000)
    tie_b = _img("beta.png", width=1000, height=1000, size_bytes=50_000)
    assert select_better_media(tie_b, tie_a, prefer_a=None) == (tie_a, tie_b)
