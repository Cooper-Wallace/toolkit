"""Video probing and frame-based perceptual hashing utilities."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from PIL import Image

from toolkit.media_dedup.hashing import compute_dhash, hamming_distance
from toolkit.media_dedup.models import MediaFile


def ffmpeg_available() -> bool:
    """Return True if the ffmpeg binary is available on PATH."""
    return shutil.which("ffmpeg") is not None


def ffprobe_available() -> bool:
    """Return True if the ffprobe binary is available on PATH."""
    return shutil.which("ffprobe") is not None


def _to_int(value: Any, default: int = 0) -> int:
    """Safely parse an integer metadata field from ffprobe output."""
    if value is None:
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _to_float(value: Any, default: float = 0.0) -> float:
    """Safely parse a floating-point metadata field from ffprobe output."""
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def probe_video(path: Path) -> dict[str, Any] | None:
    """Probe video stream metadata using ffprobe.

    Returns a dictionary containing ``width``, ``height``, ``duration``, ``bit_rate``,
    and ``codec_name``, or ``None`` if ffprobe is unavailable, times out, or the file
    contains no valid video stream.
    """
    if not ffprobe_available():
        return None

    try:
        proc = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    if proc.returncode != 0 or not proc.stdout:
        return None

    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        return None

    if not isinstance(payload, dict):
        return None

    streams = payload.get("streams")
    if not isinstance(streams, list):
        return None

    video_stream: dict[str, Any] | None = None
    for stream in streams:
        if isinstance(stream, dict) and stream.get("codec_type") == "video":
            video_stream = stream
            break

    if video_stream is None:
        return None

    fmt = payload.get("format")
    fmt_dict = fmt if isinstance(fmt, dict) else {}

    width = _to_int(video_stream.get("width"))
    height = _to_int(video_stream.get("height"))
    if width <= 0 or height <= 0:
        return None
    duration = _to_float(video_stream.get("duration"))
    if duration <= 0.0:
        duration = _to_float(fmt_dict.get("duration"))

    bit_rate = _to_int(video_stream.get("bit_rate"))
    if bit_rate <= 0:
        bit_rate = _to_int(fmt_dict.get("bit_rate"))

    raw_codec = video_stream.get("codec_name")
    codec_name = str(raw_codec) if isinstance(raw_codec, str) else ""

    return {
        "width": width,
        "height": height,
        "duration": duration,
        "bit_rate": bit_rate,
        "codec_name": codec_name,
    }


def extract_video_frame_hashes(
    path: Path,
    duration: float,
    sample_points: tuple[float, ...] = (0.15, 0.40, 0.65, 0.85),
) -> tuple[int, ...]:
    """Extract representative frames with ffmpeg and compute 64-bit dHashes.

    Degrades safely to ``()`` if ffmpeg is missing or frame extraction fails.
    """
    if not ffmpeg_available():
        return ()

    if duration <= 0.5:
        timestamps: tuple[float, ...] = (0.0,)
    else:
        timestamps = tuple(max(0.0, duration * point) for point in sample_points)

    hashes: list[int] = []
    for timestamp in timestamps:
        try:
            proc = subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-ss",
                    f"{timestamp:.3f}",
                    "-i",
                    str(path),
                    "-frames:v",
                    "1",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "png",
                    "-",
                ],
                capture_output=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return ()

        if proc.returncode != 0 or not proc.stdout:
            continue

        try:
            with Image.open(io.BytesIO(proc.stdout)) as frame_img:
                hashes.append(compute_dhash(frame_img))
        except Exception:
            continue

    return tuple(hashes)


def videos_are_similar(
    a: MediaFile,
    b: MediaFile,
    duration_tolerance_ratio: float = 0.05,
    min_duration_tolerance_sec: float = 2.0,
    max_mean_distance: float = 10.0,
) -> tuple[bool, int | None]:
    """Check whether two videos match based on duration and pairwise frame dHashes.

    Returns ``(is_similar, rounded_mean_distance)``.
    """
    if not a.frame_hashes or not b.frame_hashes:
        return False, None

    if len(a.frame_hashes) != len(b.frame_hashes):
        return False, None

    if a.duration > 0.0 or b.duration > 0.0:
        max_duration = max(a.duration, b.duration)
        tolerance = max(min_duration_tolerance_sec, max_duration * duration_tolerance_ratio)
        if abs(a.duration - b.duration) > tolerance:
            return False, None

    distances = [
        hamming_distance(hash_a, hash_b)
        for hash_a, hash_b in zip(a.frame_hashes, b.frame_hashes, strict=True)
    ]
    mean_distance = sum(distances) / len(distances)
    rounded_distance = round(mean_distance)
    return mean_distance <= max_mean_distance, rounded_distance
