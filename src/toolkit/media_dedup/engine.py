"""Core orchestration engine for media deduplication and smart subject renaming."""

from __future__ import annotations

import json
import shutil
import subprocess
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from toolkit.media_dedup.hashing import (
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    are_graphically_crop_compatible,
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
    is_authentic_filename,
    plan_renames,
    slugify_subject,
)
from toolkit.media_dedup.quality import rank_group
from toolkit.media_dedup.video import (
    extract_video_frame_hashes,
    ffmpeg_available,
    ffprobe_available,
    probe_video,
    videos_are_similar,
)

_DEFAULT_QUARANTINE_NAME = ".dedup-quarantine"
_MANIFEST_FILENAME = "manifest.json"
_MISSING_FFMPEG_WARNING = (
    "ffmpeg/ffprobe not found; skipping visual video deduplication (exact hash dedup still ran)."
)


@dataclass
class CleanOptions:
    """Configuration options controlling a media deduplication and rename run."""

    target_dir: Path
    apply: bool = False
    recursive: bool = False
    action: DuplicateAction = DuplicateAction.QUARANTINE
    quarantine_dir: Path | None = None
    dhash_threshold: int = 8
    check_crops: bool = True
    check_watermarks: bool = True
    check_videos: bool = True
    video_hash_threshold: float = 10.0
    rename: bool = True
    rename_only: bool = False
    subject: str | None = None
    include_generic_renames: bool = True
    include_hash_renames: bool = True


class _UnionFind:
    """Disjoint-set structure for clustering pairwise duplicate relationships."""

    def __init__(self, size: int) -> None:
        self._parent = list(range(size))
        self._rank = [0] * size

    def find(self, item: int) -> int:
        root = item
        while self._parent[root] != root:
            root = self._parent[root]
        while self._parent[item] != root:
            nxt = self._parent[item]
            self._parent[item] = root
            item = nxt
        return root

    def union(self, a: int, b: int) -> None:
        root_a = self.find(a)
        root_b = self.find(b)
        if root_a == root_b:
            return
        if self._rank[root_a] < self._rank[root_b]:
            self._parent[root_a] = root_b
        elif self._rank[root_a] > self._rank[root_b]:
            self._parent[root_b] = root_a
        else:
            self._parent[root_b] = root_a
            self._rank[root_a] += 1

    def clusters(self) -> list[list[int]]:
        grouped: dict[int, list[int]] = defaultdict(list)
        for idx in range(len(self._parent)):
            grouped[self.find(idx)].append(idx)
        return [members for members in grouped.values() if len(members) >= 2]


@dataclass(frozen=True)
class _ImageEdge:
    """Pairwise perceptual, watermark, or crop match between two image indices."""

    idx_a: int
    idx_b: int
    reason: DuplicateReason
    distance: int | None
    preferred_idx: int | None
    detail: str


def _is_skipped_dir(dir_path: Path, quarantine_dir: Path | None) -> bool:
    """Return True if a directory must be excluded from scanning."""
    name = dir_path.name
    if name == _DEFAULT_QUARANTINE_NAME or name.startswith("."):
        return True
    if quarantine_dir is not None:
        try:
            if dir_path.resolve() == quarantine_dir.resolve():
                return True
        except OSError:
            pass
    return False


def _scan_media_files(
    target_dir: Path,
    recursive: bool,
    subject_override: str | None,
    quarantine_dir: Path | None,
    warnings: list[str],
) -> tuple[list[MediaFile], int]:
    """Scan target_dir for supported image and video files without following symlinks."""
    media_files: list[MediaFile] = []
    skipped_files = 0
    dirs_to_scan: list[Path] = [target_dir]

    while dirs_to_scan:
        current_dir = dirs_to_scan.pop(0)
        try:
            entries = sorted(current_dir.iterdir(), key=lambda p: p.name)
        except OSError as exc:
            warnings.append(f"Could not list directory '{current_dir}': {exc}")
            continue

        subdirs: list[Path] = []
        for entry in entries:
            if entry.is_symlink():
                continue

            if entry.is_dir():
                if recursive and not _is_skipped_dir(entry, quarantine_dir):
                    subdirs.append(entry)
                continue

            if not entry.is_file():
                continue

            ext = entry.suffix.lower()
            if ext in IMAGE_EXTENSIONS:
                media_type = MediaType.IMAGE
            elif ext in VIDEO_EXTENSIONS:
                media_type = MediaType.VIDEO
            else:
                skipped_files += 1
                continue

            try:
                stat = entry.stat()
            except OSError as exc:
                warnings.append(f"Could not stat file '{entry}': {exc}")
                continue

            file_subject = (
                slugify_subject(subject_override)
                if subject_override is not None
                else slugify_subject(entry.parent.name)
            )
            media_files.append(
                MediaFile(
                    path=entry,
                    media_type=media_type,
                    size_bytes=stat.st_size,
                    mtime=stat.st_mtime,
                    has_authentic_name=is_authentic_filename(entry.name, subject=file_subject),
                )
            )

        if subdirs:
            dirs_to_scan = subdirs + dirs_to_scan

    return media_files, skipped_files


def _dedup_exact_hashes(
    media_files: list[MediaFile],
    warnings: list[str],
) -> tuple[list[DuplicateGroup], set[Path]]:
    """Stage 1: Deduplicate byte-identical files using size pre-grouping and SHA-256."""
    by_size: dict[int, list[MediaFile]] = defaultdict(list)
    for media in media_files:
        by_size[media.size_bytes].append(media)

    by_digest: dict[str, list[MediaFile]] = defaultdict(list)
    for group in by_size.values():
        if len(group) < 2:
            continue
        for media in group:
            try:
                media.sha256 = compute_sha256(media.path)
            except OSError as exc:
                warnings.append(f"Could not hash file '{media.path}': {exc}")
                continue
            by_digest[media.sha256].append(media)

    groups: list[DuplicateGroup] = []
    duplicate_paths: set[Path] = set()
    for digest in sorted(by_digest):
        matches = by_digest[digest]
        if len(matches) < 2:
            continue
        ranked = rank_group(matches)
        keeper = ranked[0]
        members = [
            DuplicateMember(
                media=loser,
                reason=DuplicateReason.EXACT_HASH,
                distance=0,
                detail=f"SHA-256 match ({digest[:12]})",
            )
            for loser in ranked[1:]
        ]
        groups.append(DuplicateGroup(keeper=keeper, duplicates=members))
        for member in members:
            duplicate_paths.add(member.media.path)

    return groups, duplicate_paths


def _evaluate_image_pair(
    idx_a: int,
    idx_b: int,
    images: list[MediaFile],
    options: CleanOptions,
) -> _ImageEdge | None:
    """Compare two inspected images for perceptual, flipped, watermark, or crop matches."""
    a = images[idx_a]
    b = images[idx_b]
    if a.dhash is None or b.dhash is None:
        return None

    dist_normal = hamming_distance(a.dhash, b.dhash)
    if dist_normal <= options.dhash_threshold:
        if options.check_watermarks:
            is_wm, wm_status = detect_watermark_variant(a.path, b.path)
            if is_wm and wm_status in ("a_is_clean", "b_is_clean"):
                preferred = idx_a if wm_status == "a_is_clean" else idx_b
                return _ImageEdge(
                    idx_a=idx_a,
                    idx_b=idx_b,
                    reason=DuplicateReason.WATERMARK_VARIANT,
                    distance=dist_normal,
                    preferred_idx=preferred,
                    detail=f"Watermark variant detected ({wm_status}, dHash={dist_normal})",
                )
        return _ImageEdge(
            idx_a=idx_a,
            idx_b=idx_b,
            reason=DuplicateReason.PERCEPTUAL_MATCH,
            distance=dist_normal,
            preferred_idx=None,
            detail=f"dHash distance {dist_normal}",
        )

    dist_flipped: int | None = None
    if b.dhash_flipped is not None:
        dist_flipped = hamming_distance(a.dhash, b.dhash_flipped)
    if a.dhash_flipped is not None:
        rev_flipped = hamming_distance(b.dhash, a.dhash_flipped)
        dist_flipped = rev_flipped if dist_flipped is None else min(dist_flipped, rev_flipped)

    if dist_flipped is not None and dist_flipped <= options.dhash_threshold:
        return _ImageEdge(
            idx_a=idx_a,
            idx_b=idx_b,
            reason=DuplicateReason.FLIPPED_MATCH,
            distance=dist_flipped,
            preferred_idx=None,
            detail=f"Mirrored dHash distance {dist_flipped}",
        )

    if options.check_crops and are_graphically_crop_compatible(
        a.crop_signature, b.crop_signature
    ):
        is_crop, crop_status = detect_crop_variant(a.path, b.path)
        if is_crop and crop_status in ("a_is_full_frame", "b_is_full_frame"):
            preferred = idx_a if crop_status == "a_is_full_frame" else idx_b
            return _ImageEdge(
                idx_a=idx_a,
                idx_b=idx_b,
                reason=DuplicateReason.CROP_VARIANT,
                distance=None,
                preferred_idx=preferred,
                detail=f"Sub-crop variant detected ({crop_status})",
            )

    return None


def _pick_image_edge_for_loser(
    keeper_idx: int,
    loser_idx: int,
    cluster_edges: list[_ImageEdge],
) -> _ImageEdge | None:
    """Select the most informative edge explaining why loser_idx duplicates keeper_idx."""
    for edge in cluster_edges:
        if {edge.idx_a, edge.idx_b} == {keeper_idx, loser_idx}:
            return edge

    for edge in cluster_edges:
        if loser_idx in (edge.idx_a, edge.idx_b) and edge.preferred_idx not in (None, loser_idx):
            return edge

    for edge in cluster_edges:
        if loser_idx in (edge.idx_a, edge.idx_b):
            return edge

    return None


def _dedup_images(
    images: list[MediaFile],
    options: CleanOptions,
    warnings: list[str],
) -> tuple[list[DuplicateGroup], set[Path]]:
    """Stage 2: Deduplicate images via perceptual dHash, flip, watermark, and crop checks."""
    valid_images: list[MediaFile] = []
    for media in images:
        width, height, fmt, dhash, dhash_flipped, crop_sig = inspect_image(
            media.path,
            compute_crop_sig=options.check_crops,
        )
        if width <= 0 or height <= 0 or dhash is None:
            warnings.append(
                f"Could not decode image '{media.path}'; skipping perceptual comparison."
            )
            continue
        media.width = width
        media.height = height
        media.format_name = fmt
        media.dhash = dhash
        media.dhash_flipped = dhash_flipped
        media.crop_signature = crop_sig
        valid_images.append(media)

    n = len(valid_images)
    if n < 2:
        return [], set()

    uf = _UnionFind(n)
    edges: list[_ImageEdge] = []
    for i in range(n):
        for j in range(i + 1, n):
            edge = _evaluate_image_pair(i, j, valid_images, options)
            if edge is not None:
                uf.union(i, j)
                edges.append(edge)

    edges_by_root: dict[int, list[_ImageEdge]] = defaultdict(list)
    for edge in edges:
        edges_by_root[uf.find(edge.idx_a)].append(edge)

    groups: list[DuplicateGroup] = []
    duplicate_paths: set[Path] = set()
    for cluster in uf.clusters():
        root = uf.find(cluster[0])
        cluster_edges = edges_by_root[root]

        disqualified: set[int] = set()
        for edge in cluster_edges:
            if edge.preferred_idx is not None:
                other = edge.idx_b if edge.preferred_idx == edge.idx_a else edge.idx_a
                disqualified.add(other)

        candidate_indices = [idx for idx in cluster if idx not in disqualified]
        if not candidate_indices:
            candidate_indices = list(cluster)

        ranked_candidates = rank_group([valid_images[idx] for idx in candidate_indices])
        keeper = ranked_candidates[0]
        keeper_idx = next(idx for idx in candidate_indices if valid_images[idx] is keeper)

        losers_sorted = sorted(
            (idx for idx in cluster if idx != keeper_idx),
            key=lambda idx: str(valid_images[idx].path),
        )
        members: list[DuplicateMember] = []
        for loser_idx in losers_sorted:
            loser_media = valid_images[loser_idx]
            matched_edge = _pick_image_edge_for_loser(keeper_idx, loser_idx, cluster_edges)
            if matched_edge is not None:
                reason = matched_edge.reason
                distance = matched_edge.distance
                detail = matched_edge.detail
            else:
                reason = DuplicateReason.PERCEPTUAL_MATCH
                distance = None
                detail = "Matched via duplicate cluster"
            members.append(
                DuplicateMember(
                    media=loser_media,
                    reason=reason,
                    distance=distance,
                    detail=detail,
                )
            )
            duplicate_paths.add(loser_media.path)

        groups.append(DuplicateGroup(keeper=keeper, duplicates=members))

    return groups, duplicate_paths


def _dedup_videos(
    videos: list[MediaFile],
    options: CleanOptions,
    warnings: list[str],
) -> tuple[list[DuplicateGroup], set[Path]]:
    """Stage 3: Deduplicate videos visually via ffprobe metadata and ffmpeg frame hashes."""
    if not options.check_videos or not videos:
        return [], set()

    if not ffprobe_available() or not ffmpeg_available():
        warnings.append(_MISSING_FFMPEG_WARNING)
        return [], set()

    if len(videos) < 2:
        return [], set()

    valid_videos: list[MediaFile] = []
    for video in videos:
        info = probe_video(video.path)
        if info is None:
            warnings.append(f"Could not probe video '{video.path}'; skipping visual comparison.")
            continue
        video.width = info["width"]
        video.height = info["height"]
        video.duration = info["duration"]
        video.bit_rate = info["bit_rate"]
        video.codec_name = info["codec_name"]

        hashes = extract_video_frame_hashes(video.path, video.duration)
        if not hashes:
            warnings.append(
                f"Could not extract frame hashes for video '{video.path}'; "
                "skipping visual comparison."
            )
            continue
        video.frame_hashes = hashes
        valid_videos.append(video)

    n = len(valid_videos)
    if n < 2:
        return [], set()

    uf = _UnionFind(n)
    pair_distances: dict[tuple[int, int], int | None] = {}
    for i in range(n):
        for j in range(i + 1, n):
            similar, dist = videos_are_similar(
                valid_videos[i],
                valid_videos[j],
                max_mean_distance=options.video_hash_threshold,
            )
            if similar:
                uf.union(i, j)
                pair_distances[(i, j)] = dist
                pair_distances[(j, i)] = dist

    groups: list[DuplicateGroup] = []
    duplicate_paths: set[Path] = set()
    for cluster in uf.clusters():
        cluster_videos = [valid_videos[idx] for idx in cluster]
        ranked = rank_group(cluster_videos)
        keeper = ranked[0]
        keeper_idx = next(idx for idx in cluster if valid_videos[idx] is keeper)

        members: list[DuplicateMember] = []
        for loser in ranked[1:]:
            loser_idx = next(idx for idx in cluster if valid_videos[idx] is loser)
            dist = pair_distances.get((keeper_idx, loser_idx))
            detail = (
                f"Mean frame dHash distance {dist}"
                if dist is not None
                else "Matched via video cluster"
            )
            members.append(
                DuplicateMember(
                    media=loser,
                    reason=DuplicateReason.VIDEO_MATCH,
                    distance=dist,
                    detail=detail,
                )
            )
            duplicate_paths.add(loser.path)

        groups.append(DuplicateGroup(keeper=keeper, duplicates=members))

    return groups, duplicate_paths


def _unique_quarantine_dest(base_dest: Path) -> Path:
    """Return a non-colliding destination path inside the quarantine directory."""
    if not base_dest.exists():
        return base_dest
    counter = 1
    while True:
        candidate = base_dest.with_name(f"{base_dest.stem}_{counter}{base_dest.suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def _load_manifest(manifest_path: Path, warnings: list[str]) -> list[dict[str, Any]]:
    """Load existing quarantine manifest entries safely, or return an empty list."""
    if not manifest_path.exists():
        return []
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        warnings.append(f"Could not read existing manifest '{manifest_path}': {exc}")
        return []
    if isinstance(raw, list):
        return [entry for entry in raw if isinstance(entry, dict)]
    warnings.append(f"Unexpected manifest format in '{manifest_path}'; starting new manifest list.")
    return []


def _quarantine_duplicate(
    target_dir: Path,
    quarantine_dir: Path,
    keeper_path: Path,
    member: DuplicateMember,
    manifest_entries: list[dict[str, Any]],
) -> None:
    """Move a duplicate file into quarantine_dir preserving relative structure."""
    quarantine_dir.mkdir(parents=True, exist_ok=True)
    src = member.media.path
    try:
        rel = src.relative_to(target_dir)
    except ValueError:
        rel = Path(src.name)

    dest = _unique_quarantine_dest(quarantine_dir / rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dest))

    manifest_entries.append(
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "original_path": str(src),
            "quarantined_path": str(dest),
            "keeper_path": str(keeper_path),
            "reason": member.reason.value,
            "size_bytes": member.media.size_bytes,
        }
    )


def _apply_duplicate_actions(
    duplicate_groups: list[DuplicateGroup],
    options: CleanOptions,
    target_dir: Path,
    quarantine_dir: Path,
    warnings: list[str],
) -> Path | None:
    """Execute quarantine, trash, or delete actions on detected duplicates."""
    if not duplicate_groups:
        return quarantine_dir if options.action == DuplicateAction.QUARANTINE else None

    manifest_path = quarantine_dir / _MANIFEST_FILENAME
    manifest_entries: list[dict[str, Any]] = []
    manifest_loaded = False
    used_quarantine = options.action == DuplicateAction.QUARANTINE

    gio_bin = shutil.which("gio") if options.action == DuplicateAction.TRASH else None
    warned_missing_gio = False

    def _ensure_manifest_loaded() -> None:
        nonlocal manifest_loaded, manifest_entries
        if not manifest_loaded:
            manifest_entries = _load_manifest(manifest_path, warnings)
            manifest_loaded = True

    for group in duplicate_groups:
        for member in group.duplicates:
            dup_path = member.media.path
            if options.action == DuplicateAction.QUARANTINE:
                _ensure_manifest_loaded()
                try:
                    _quarantine_duplicate(
                        target_dir=target_dir,
                        quarantine_dir=quarantine_dir,
                        keeper_path=group.keeper.path,
                        member=member,
                        manifest_entries=manifest_entries,
                    )
                except OSError as exc:
                    warnings.append(f"Failed to quarantine '{dup_path}': {exc}")

            elif options.action == DuplicateAction.TRASH:
                trashed = False
                if gio_bin is not None:
                    try:
                        proc = subprocess.run(
                            [gio_bin, "trash", str(dup_path)],
                            capture_output=True,
                            text=True,
                            timeout=15,
                            check=False,
                        )
                        if proc.returncode == 0:
                            trashed = True
                        else:
                            err_msg = proc.stderr.strip() or f"exit code {proc.returncode}"
                            warnings.append(
                                f"gio trash failed for '{dup_path}' ({err_msg}); "
                                "falling back to quarantine."
                            )
                    except (OSError, subprocess.SubprocessError) as exc:
                        warnings.append(
                            f"gio trash failed for '{dup_path}' ({exc}); "
                            "falling back to quarantine."
                        )
                elif not warned_missing_gio:
                    warnings.append(
                        "gio command not found; falling back to quarantine instead of system Trash."
                    )
                    warned_missing_gio = True

                if not trashed:
                    used_quarantine = True
                    _ensure_manifest_loaded()
                    try:
                        _quarantine_duplicate(
                            target_dir=target_dir,
                            quarantine_dir=quarantine_dir,
                            keeper_path=group.keeper.path,
                            member=member,
                            manifest_entries=manifest_entries,
                        )
                    except OSError as exc:
                        warnings.append(f"Failed to quarantine '{dup_path}': {exc}")

            elif options.action == DuplicateAction.DELETE:
                try:
                    dup_path.unlink()
                except OSError as exc:
                    warnings.append(f"Failed to delete '{dup_path}': {exc}")

    if manifest_loaded and manifest_entries:
        quarantine_dir.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(manifest_entries, indent=2), encoding="utf-8")

    return quarantine_dir if used_quarantine else None


def _apply_renames(renames: list[RenameAction], warnings: list[str]) -> list[RenameAction]:
    """Perform collision-safe atomic two-phase renames on disk."""
    if not renames:
        return []

    staged: list[tuple[RenameAction, Path]] = []
    for action in renames:
        if not action.source.exists():
            warnings.append(f"Skipped rename '{action.source}': source file does not exist.")
            continue
        if action.target.exists():
            warnings.append(
                f"Skipped rename '{action.source.name}' -> '{action.target.name}': "
                "target already exists."
            )
            continue

        tmp_path = action.source.with_name(f".__dedup_tmp_{uuid.uuid4().hex}_{action.source.name}")
        while tmp_path.exists():
            tmp_path = action.source.with_name(
                f".__dedup_tmp_{uuid.uuid4().hex}_{action.source.name}"
            )

        try:
            action.source.rename(tmp_path)
            staged.append((action, tmp_path))
        except OSError as exc:
            warnings.append(f"Failed to stage rename '{action.source}': {exc}")

    applied_renames: list[RenameAction] = []
    for action, tmp_path in staged:
        if action.target.exists():
            warnings.append(
                f"Skipped rename '{action.source.name}' -> '{action.target.name}': "
                "target already exists."
            )
            try:
                tmp_path.rename(action.source)
            except OSError as exc:
                warnings.append(f"Failed to restore staged file '{tmp_path}': {exc}")
            continue

        try:
            tmp_path.rename(action.target)
            applied_renames.append(action)
        except OSError as exc:
            warnings.append(
                f"Failed to rename '{action.source.name}' -> '{action.target.name}': {exc}"
            )
            try:
                tmp_path.rename(action.source)
            except OSError as restore_exc:
                warnings.append(f"Failed to restore staged file '{tmp_path}': {restore_exc}")

    return applied_renames


def clean_directory(options: CleanOptions) -> CleanReport:
    """Scan, deduplicate, and optionally rename media files inside options.target_dir."""
    target_dir = Path(options.target_dir)
    if not target_dir.exists():
        raise FileNotFoundError(f"Target directory does not exist: {target_dir}")
    if not target_dir.is_dir():
        raise NotADirectoryError(f"Target path is not a directory: {target_dir}")

    effective_quarantine_dir = (
        Path(options.quarantine_dir)
        if options.quarantine_dir is not None
        else target_dir / _DEFAULT_QUARANTINE_NAME
    )

    warnings: list[str] = []
    media_files, skipped_files = _scan_media_files(
        target_dir=target_dir,
        recursive=options.recursive,
        subject_override=options.subject,
        quarantine_dir=effective_quarantine_dir,
        warnings=warnings,
    )

    scanned_images = sum(1 for m in media_files if m.media_type == MediaType.IMAGE)
    scanned_videos = sum(1 for m in media_files if m.media_type == MediaType.VIDEO)

    duplicate_groups: list[DuplicateGroup] = []
    duplicate_paths: set[Path] = set()

    if not options.rename_only:
        exact_groups, exact_dups = _dedup_exact_hashes(media_files, warnings)
        duplicate_groups.extend(exact_groups)
        duplicate_paths.update(exact_dups)

        remaining_images = [
            m
            for m in media_files
            if m.media_type == MediaType.IMAGE and m.path not in duplicate_paths
        ]
        image_groups, image_dups = _dedup_images(remaining_images, options, warnings)
        duplicate_groups.extend(image_groups)
        duplicate_paths.update(image_dups)

        remaining_videos = [
            m
            for m in media_files
            if m.media_type == MediaType.VIDEO and m.path not in duplicate_paths
        ]
        video_groups, video_dups = _dedup_videos(remaining_videos, options, warnings)
        duplicate_groups.extend(video_groups)
        duplicate_paths.update(video_dups)

    bytes_reclaimable = sum(
        member.media.size_bytes
        for group in duplicate_groups
        for member in group.duplicates
    )

    report_quarantine_dir: Path | None = (
        effective_quarantine_dir if options.action == DuplicateAction.QUARANTINE else None
    )
    if options.apply and not options.rename_only:
        applied_quarantine = _apply_duplicate_actions(
            duplicate_groups=duplicate_groups,
            options=options,
            target_dir=target_dir,
            quarantine_dir=effective_quarantine_dir,
            warnings=warnings,
        )
        if applied_quarantine is not None:
            report_quarantine_dir = applied_quarantine

    renames: list[RenameAction] = []
    if options.rename:
        surviving_files = [m.path for m in media_files if m.path not in duplicate_paths]
        by_parent: dict[Path, list[Path]] = defaultdict(list)
        for path in surviving_files:
            by_parent[path.parent].append(path)

        planned_renames: list[RenameAction] = []
        for parent_dir in sorted(by_parent):
            subject = (
                slugify_subject(options.subject)
                if options.subject is not None
                else slugify_subject(parent_dir.name)
            )
            plan_items = plan_renames(
                by_parent[parent_dir],
                subject=subject,
                include_generic=options.include_generic_renames,
                include_hashes=options.include_hash_renames,
            )
            for item in plan_items:
                planned_renames.append(
                    RenameAction(
                        source=item.source,
                        target=item.target,
                        reason=item.reason,
                        original_kind=item.original_kind.value,
                    )
                )

        if options.apply:
            renames = _apply_renames(planned_renames, warnings)
        else:
            renames = planned_renames

    return CleanReport(
        scanned_images=scanned_images,
        scanned_videos=scanned_videos,
        skipped_files=skipped_files,
        warnings=warnings,
        duplicate_groups=duplicate_groups,
        renames=renames,
        bytes_reclaimable=bytes_reclaimable,
        applied=options.apply,
        action_mode=options.action,
        quarantine_dir=report_quarantine_dir,
    )
