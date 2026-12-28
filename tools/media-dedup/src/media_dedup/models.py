"""Core models for media deduplication."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class MediaType(str, Enum):
    """Supported media categories."""

    IMAGE = "image"
    VIDEO = "video"


class DuplicateReason(str, Enum):
    """Classification of why a media item was marked as a duplicate."""

    EXACT_HASH = "exact_hash"
    PERCEPTUAL_MATCH = "perceptual_match"
    FLIPPED_MATCH = "flipped_match"
    WATERMARK_VARIANT = "watermark_variant"
    CROP_VARIANT = "crop_variant"
    VIDEO_MATCH = "video_match"


class DuplicateAction(str, Enum):
    """Action taken on detected duplicate files."""

    QUARANTINE = "quarantine"
    TRASH = "trash"
    DELETE = "delete"


@dataclass
class MediaFile:
    """Metadata and perceptual signatures for a scanned media file."""

    path: Path
    media_type: MediaType
    size_bytes: int
    mtime: float
    sha256: str = ""
    width: int = 0
    height: int = 0
    format_name: str = ""
    duration: float = 0.0
    bit_rate: int = 0
    codec_name: str = ""
    dhash: int | None = None
    dhash_flipped: int | None = None
    crop_signature: dict[str, Any] | None = None
    frame_hashes: tuple[int, ...] = ()
    has_authentic_name: bool = False

    @property
    def pixel_count(self) -> int:
        """Total pixel area of the media frame."""
        return self.width * self.height

    @property
    def extension(self) -> str:
        """Normalized lowercase file extension including leading dot."""
        return self.path.suffix.lower()

    def to_dict(self) -> dict[str, Any]:
        """Serialize media metadata to a JSON-compatible dictionary."""
        return {
            "path": str(self.path),
            "media_type": self.media_type.value,
            "size_bytes": self.size_bytes,
            "mtime": self.mtime,
            "sha256": self.sha256,
            "width": self.width,
            "height": self.height,
            "format_name": self.format_name,
            "duration": self.duration,
            "bit_rate": self.bit_rate,
            "codec_name": self.codec_name,
            "dhash": self.dhash,
            "dhash_flipped": self.dhash_flipped,
            "crop_signature": self.crop_signature,
            "frame_hashes": list(self.frame_hashes),
            "has_authentic_name": self.has_authentic_name,
        }


@dataclass
class DuplicateMember:
    """A duplicate item linked to a higher-priority keeper."""

    media: MediaFile
    reason: DuplicateReason
    distance: int | None = None
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize duplicate member to a JSON-compatible dictionary."""
        return {
            "media": self.media.to_dict(),
            "reason": self.reason.value,
            "distance": self.distance,
            "detail": self.detail,
        }


@dataclass
class DuplicateGroup:
    """A group of duplicate media items anchored by a single keeper."""

    keeper: MediaFile
    duplicates: list[DuplicateMember] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize duplicate group to a JSON-compatible dictionary."""
        return {
            "keeper": self.keeper.to_dict(),
            "duplicates": [member.to_dict() for member in self.duplicates],
        }


@dataclass
class RenameAction:
    """A file rename operation proposed or executed during cleanup."""

    source: Path
    target: Path
    reason: str
    original_kind: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize rename action to a JSON-compatible dictionary."""
        return {
            "source": str(self.source),
            "target": str(self.target),
            "reason": self.reason,
            "original_kind": self.original_kind,
        }


@dataclass
class CleanReport:
    """Summary report of a media deduplication scan or clean run."""

    scanned_images: int
    scanned_videos: int
    skipped_files: int
    warnings: list[str]
    duplicate_groups: list[DuplicateGroup]
    renames: list[RenameAction]
    bytes_reclaimable: int
    applied: bool
    action_mode: DuplicateAction
    quarantine_dir: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize the full report for JSON output."""
        return {
            "scanned_images": self.scanned_images,
            "scanned_videos": self.scanned_videos,
            "skipped_files": self.skipped_files,
            "warnings": list(self.warnings),
            "duplicate_groups": [group.to_dict() for group in self.duplicate_groups],
            "renames": [rename.to_dict() for rename in self.renames],
            "bytes_reclaimable": self.bytes_reclaimable,
            "applied": self.applied,
            "action_mode": self.action_mode.value,
            "quarantine_dir": str(self.quarantine_dir) if self.quarantine_dir is not None else None,
        }
