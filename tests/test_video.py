"""Tests for video probing, frame dHash extraction, and similarity detection."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from toolkit.media_dedup.models import MediaFile, MediaType
from toolkit.media_dedup.quality import select_better_media
from toolkit.media_dedup.video import (
    extract_video_frame_hashes,
    ffmpeg_available,
    ffprobe_available,
    probe_video,
    videos_are_similar,
)


def _video_media(
    name: str,
    width: int = 640,
    height: int = 480,
    duration: float = 2.0,
    bit_rate: int = 500_000,
    size_bytes: int = 100_000,
    frame_hashes: tuple[int, ...] = (),
) -> MediaFile:
    return MediaFile(
        path=Path("/tmp/videos") / name,
        media_type=MediaType.VIDEO,
        size_bytes=size_bytes,
        mtime=1_700_000_000.0,
        width=width,
        height=height,
        duration=duration,
        bit_rate=bit_rate,
        frame_hashes=frame_hashes,
    )


def test_video_tools_missing_safe_degrade(tmp_path: Path) -> None:
    dummy_video = tmp_path / "clip.mp4"
    dummy_video.write_bytes(b"not-a-real-video")

    with patch("toolkit.media_dedup.video.shutil.which", return_value=None):
        assert ffmpeg_available() is False
        assert ffprobe_available() is False
        assert probe_video(dummy_video) is None
        assert extract_video_frame_hashes(dummy_video, duration=2.0) == ()


def test_probe_video_and_extract_handles_subprocess_failures(tmp_path: Path) -> None:
    dummy_video = tmp_path / "broken.mp4"
    dummy_video.write_bytes(b"corrupt")

    with patch("toolkit.media_dedup.video.ffprobe_available", return_value=True):
        with patch(
            "toolkit.media_dedup.video.subprocess.run",
            side_effect=OSError("ffprobe failed"),
        ):
            assert probe_video(dummy_video) is None

        bad_json = subprocess.CompletedProcess(
            args=["ffprobe"], returncode=0, stdout="{not-json", stderr=""
        )
        with patch("toolkit.media_dedup.video.subprocess.run", return_value=bad_json):
            assert probe_video(dummy_video) is None

        no_video = subprocess.CompletedProcess(
            args=["ffprobe"],
            returncode=0,
            stdout='{"streams": [{"codec_type": "audio"}], "format": {}}',
            stderr="",
        )
        with patch("toolkit.media_dedup.video.subprocess.run", return_value=no_video):
            assert probe_video(dummy_video) is None

    with patch("toolkit.media_dedup.video.ffmpeg_available", return_value=True):
        with patch(
            "toolkit.media_dedup.video.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd=["ffmpeg"], timeout=15),
        ):
            assert extract_video_frame_hashes(dummy_video, duration=0.4) == ()


def test_videos_are_similar_cases() -> None:
    v1 = _video_media("a.mp4", duration=10.0, frame_hashes=(0x0F0F, 0xAAAA, 0x1234, 0x5555))
    v2 = _video_media("b.mp4", duration=10.3, frame_hashes=(0x0F0E, 0xAAAB, 0x1234, 0x5554))
    similar, dist = videos_are_similar(v1, v2)
    assert similar is True
    assert dist == 1

    v_long = _video_media("long.mp4", duration=30.0, frame_hashes=(0x0F0F, 0xAAAA, 0x1234, 0x5555))
    assert videos_are_similar(v1, v_long) == (False, None)

    v_empty = _video_media("empty.mp4", duration=10.0, frame_hashes=())
    assert videos_are_similar(v1, v_empty) == (False, None)

    v_short_hashes = _video_media("short.mp4", duration=10.0, frame_hashes=(0x0F0F, 0xAAAA))
    assert videos_are_similar(v1, v_short_hashes) == (False, None)


@pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg and ffprobe are required for synthetic video integration test",
)
def test_synthetic_videos_integration_detects_duplicate_and_prefers_640x480(
    tmp_path: Path,
) -> None:
    vid_640 = tmp_path / "clip_640x480.mp4"
    vid_320 = tmp_path / "clip_320x240.mp4"

    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=2:size=640x480:rate=15",
            "-filter_complex",
            "[0:v]split=2[hi][lo];[lo]scale=320:240[lo_scaled]",
            "-map",
            "[hi]",
            "-pix_fmt",
            "yuv420p",
            str(vid_640),
            "-map",
            "[lo_scaled]",
            "-pix_fmt",
            "yuv420p",
            str(vid_320),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"ffmpeg failed: {proc.stderr}"

    info_640 = probe_video(vid_640)
    info_320 = probe_video(vid_320)
    assert info_640 is not None
    assert info_320 is not None
    assert (info_640["width"], info_640["height"]) == (640, 480)
    assert (info_320["width"], info_320["height"]) == (320, 240)
    assert info_640["duration"] == pytest.approx(2.0, abs=0.25)
    assert info_320["duration"] == pytest.approx(2.0, abs=0.25)

    hashes_640 = extract_video_frame_hashes(vid_640, info_640["duration"])
    hashes_320 = extract_video_frame_hashes(vid_320, info_320["duration"])
    assert len(hashes_640) == 4
    assert len(hashes_320) == 4

    media_640 = MediaFile(
        path=vid_640,
        media_type=MediaType.VIDEO,
        size_bytes=vid_640.stat().st_size,
        mtime=vid_640.stat().st_mtime,
        width=info_640["width"],
        height=info_640["height"],
        duration=info_640["duration"],
        bit_rate=info_640["bit_rate"],
        codec_name=info_640["codec_name"],
        frame_hashes=hashes_640,
    )
    media_320 = MediaFile(
        path=vid_320,
        media_type=MediaType.VIDEO,
        size_bytes=vid_320.stat().st_size,
        mtime=vid_320.stat().st_mtime,
        width=info_320["width"],
        height=info_320["height"],
        duration=info_320["duration"],
        bit_rate=info_320["bit_rate"],
        codec_name=info_320["codec_name"],
        frame_hashes=hashes_320,
    )

    is_similar, mean_dist = videos_are_similar(media_320, media_640)
    assert is_similar is True
    assert mean_dist is not None
    assert mean_dist <= 10

    winner, loser = select_better_media(media_320, media_640)
    assert winner is media_640
    assert loser is media_320
