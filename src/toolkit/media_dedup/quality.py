"""Media quality ranking and keeper selection utilities."""

from __future__ import annotations

from toolkit.media_dedup.models import MediaFile, MediaType

IMAGE_FORMAT_QUALITY: dict[str, int] = {
    ".png": 4,
    ".tif": 4,
    ".tiff": 4,
    ".bmp": 4,
    ".webp": 3,
    ".jpg": 2,
    ".jpeg": 2,
    ".gif": 1,
}

_FORMAT_NAME_ALIASES: dict[str, int] = {
    "PNG": 4,
    "TIFF": 4,
    "TIF": 4,
    "BMP": 4,
    "WEBP": 3,
    "JPEG": 2,
    "JPG": 2,
    "GIF": 1,
}


def _image_format_tier(media: MediaFile) -> int:
    """Return numeric format quality tier for an image."""
    tier = IMAGE_FORMAT_QUALITY.get(media.extension)
    if tier is not None:
        return tier
    if media.format_name:
        return _FORMAT_NAME_ALIASES.get(media.format_name.upper(), 0)
    return 0


def image_quality_key(media: MediaFile) -> tuple[int, int, int, int]:
    """Return a higher-is-better quality ranking tuple for an image."""
    return (
        media.pixel_count,
        _image_format_tier(media),
        media.size_bytes,
        1 if media.has_authentic_name else 0,
    )


def video_quality_key(media: MediaFile) -> tuple[int, int, int, int, int]:
    """Return a higher-is-better quality ranking tuple for a video."""
    return (
        media.pixel_count,
        media.bit_rate,
        int(media.duration * 10),
        media.size_bytes,
        1 if media.has_authentic_name else 0,
    )


def _quality_key(media: MediaFile) -> tuple[int, ...]:
    """Return the quality ranking tuple matching the media item's type."""
    if media.media_type == MediaType.VIDEO:
        return video_quality_key(media)
    return image_quality_key(media)


def select_better_media(
    a: MediaFile,
    b: MediaFile,
    prefer_a: bool | None = None,
) -> tuple[MediaFile, MediaFile]:
    """Compare two media files and return ``(winner, loser)``.

    When ``prefer_a`` is provided (e.g., from watermark or crop detection), it takes
    precedence. Otherwise, quality keys are compared with deterministic tie-breaking
    favoring the lexicographically smaller path.
    """
    if prefer_a is True:
        return a, b
    if prefer_a is False:
        return b, a

    key_a = _quality_key(a)
    key_b = _quality_key(b)
    if key_a > key_b:
        return a, b
    if key_b > key_a:
        return b, a
    return (a, b) if str(a.path) <= str(b.path) else (b, a)


def rank_group(members: list[MediaFile]) -> list[MediaFile]:
    """Sort media files from highest quality to lowest quality deterministically."""
    by_path = sorted(members, key=lambda media: str(media.path))
    return sorted(by_path, key=_quality_key, reverse=True)
