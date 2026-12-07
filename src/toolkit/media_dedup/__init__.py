"""Core media deduplication models, engine, hashing, video analysis, naming, and ranking."""

from __future__ import annotations

from toolkit.media_dedup.engine import CleanOptions, clean_directory
from toolkit.media_dedup.hashing import (
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    are_graphically_crop_compatible,
    compute_crop_signature,
    compute_dhash,
    compute_dhash_from_path,
    compute_sha256,
    detect_crop_variant,
    detect_watermark_variant,
    hamming_distance,
    inspect_image,
)
from toolkit.media_dedup.models import (
    CleanReport,
    DuplicateAction,
    DuplicateGroup,
    DuplicateMember,
    DuplicateReason,
    MediaFile,
    MediaType,
    RenameAction,
)
from toolkit.media_dedup.naming import (
    FilenameKind,
    classify_filename,
    is_authentic_filename,
    plan_renames,
    slugify_subject,
)
from toolkit.media_dedup.quality import (
    IMAGE_FORMAT_QUALITY,
    image_quality_key,
    rank_group,
    select_better_media,
    video_quality_key,
)
from toolkit.media_dedup.video import (
    extract_video_frame_hashes,
    ffmpeg_available,
    ffprobe_available,
    probe_video,
    videos_are_similar,
)

__all__ = [
    "IMAGE_EXTENSIONS",
    "IMAGE_FORMAT_QUALITY",
    "VIDEO_EXTENSIONS",
    "CleanOptions",
    "CleanReport",
    "DuplicateAction",
    "DuplicateGroup",
    "DuplicateMember",
    "DuplicateReason",
    "FilenameKind",
    "MediaFile",
    "MediaType",
    "RenameAction",
    "are_graphically_crop_compatible",
    "classify_filename",
    "clean_directory",
    "compute_crop_signature",
    "compute_dhash",
    "compute_dhash_from_path",
    "compute_sha256",
    "detect_crop_variant",
    "detect_watermark_variant",
    "extract_video_frame_hashes",
    "ffmpeg_available",
    "ffprobe_available",
    "hamming_distance",
    "image_quality_key",
    "inspect_image",
    "is_authentic_filename",
    "plan_renames",
    "probe_video",
    "rank_group",
    "select_better_media",
    "slugify_subject",
    "video_quality_key",
    "videos_are_similar",
]
