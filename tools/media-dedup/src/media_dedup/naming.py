"""Smart filename classification and subject-based renaming for media deduplication."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

# Unix timestamp bounds covering 2000-01-01T00:00:00Z through 2099-12-31T23:59:59Z
_UNIX_SEC_MIN = 946_684_800
_UNIX_SEC_MAX = 4_102_444_800
_UNIX_MS_MIN = _UNIX_SEC_MIN * 1000
_UNIX_MS_MAX = _UNIX_SEC_MAX * 1000

_VOWELS = frozenset("aeiouyAEIOUY")

_FILE_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,5}$")
_TIME_TRAILING_DIGITS_RE = re.compile(r"(?:^|[\s._-])\d{1,2}\.\d{2}\.\d{2}$")

_COPY_SUFFIX_RE = re.compile(
    r"(?:"
    r"\s*\(\d+\)"
    r"|\s*-\s*copy(?:\s*\(\d+\))?"
    r"|~(?:\d+|orig)"
    r"|(?:[_-](?:orig|original|copy))"
    r")$",
    re.IGNORECASE,
)

# Trailing small numeric copy/variant counters (e.g. `_0`, `-1`) used on timestamps/hashes
_INDEX_SUFFIX_RE = re.compile(r"[_-]\d{1,3}$")

# Date and time building blocks (years 1990-2099, months 01-12, days 01-31)
_DATE_SEP_PART = r"(?:199\d|20\d{2})[-_.](?:0[1-9]|1[0-2])[-_.](?:0[1-9]|[12]\d|3[01])"
_DATE_COMPACT_PART = r"(?:199\d|20\d{2})(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])"
_TIME_PART = (
    r"(?:[01]?\d|2[0-3])(?:[-_.:][0-5]\d){2}"
    r"(?:[._-]\d{1,6})?"
    r"(?:\s*(?:AM|PM))?"
)
_TIME_COMPACT_PART = r"(?:[01]\d|2[0-3])[0-5]\d[0-5]\d(?:[-_.]?\d{1,6})?"

_PURE_DATE_TIME_RE = re.compile(
    rf"^(?:{_DATE_SEP_PART}|{_DATE_COMPACT_PART})"
    rf"(?:[\sT_-]+(?:{_TIME_PART}|{_TIME_COMPACT_PART}))?"
    rf"(?:[_-]\d{{1,4}})?$",
    re.IGNORECASE,
)

_DEVICE_DATE_PREFIX_RE = re.compile(
    rf"^(?:"
    rf"(?:IMG|VID|PXL|MVIMG|DCIM|DSC|MOV|CAPTURE|CLIP|REC|PHOTO|VIDEO|IMAGE|SNAP)"
    rf"[_-](?:{_DATE_SEP_PART}|{_DATE_COMPACT_PART})"
    rf"(?:[T_ -]+(?:{_TIME_PART}|{_TIME_COMPACT_PART}))?"
    rf"(?:[_.-](?:\d{{1,4}}|MP|HDR|NIGHT|PORTRAIT|COVER|EFFECTS|RAW-\d+))*"
    rf"|(?:Screenshot|Screen\s*Shot|WhatsApp\s+(?:Image|Video)|signal)"
    rf"(?:[\s_-]+from)?[\s_-]+"
    rf"(?:{_DATE_SEP_PART}|{_DATE_COMPACT_PART})"
    rf"(?:(?:\s+at\s+|[\s_-]+)(?:{_TIME_PART}|{_TIME_COMPACT_PART}))?"
    rf"(?:[_.-](?:\d{{1,4}}|[A-Za-z0-9.]+))*"
    rf"|(?:Snapinsta|SaveInsta)(?:\.app)?[_-].+"
    rf")$",
    re.IGNORECASE,
)

_UNIX_TIMESTAMP_RE = re.compile(r"^(\d{10}|\d{13})(?:\.\d{1,6})?(?:[_-]\d{1,6})?$")

_PURE_DIGITS_RE = re.compile(r"^\d+$")

_CAMERA_COUNTER_RE = re.compile(
    r"^(?:"
    r"(?:IMG|DSC[FN]?|DCIM|MOV|MVI|VID|SAM|CIMG|GOPR)[_-]?E?\d{2,8}"
    r"|_DSC\d{3,8}"
    r"|_MG_\d{3,8}"
    r"|P\d{6,8}"
    r"|P[A-C0-9]\d{6}"
    r"|G[PHX]\d{6}"
    r")(?:[_-]\d{1,3})?$",
    re.IGNORECASE,
)

_GENERIC_STEM_RE = re.compile(
    r"^(?:"
    r"(?:download|downloads|image|images|photo|photos|picture|pictures|video|videos"
    r"|untitled|file|media|sample|thumb|thumbnail|copy|attachment|unknown|temp|tmp"
    r"|screenshot|snapshot|capture)"
    r"(?:[\s_-]*\d{1,6})?"
    r"|received_\d{6,}"
    r")$",
    re.IGNORECASE,
)

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
_HEX_HASH_RE = re.compile(r"^[0-9a-f]{16,}$", re.IGNORECASE)
_PLATFORM_NUMERIC_ID_RE = re.compile(r"^\d{6,}(?:_\d{6,})+(?:_[a-z])?$", re.IGNORECASE)
_ALNUM_ONLY_RE = re.compile(r"^[A-Za-z0-9]+$")
_CAMEL_SEGMENTS_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z][a-z]|\d|$)")


class FilenameKind(str, Enum):
    """Classification categories for media filenames."""

    AUTHENTIC = "authentic"
    DOWNLOAD_DATE = "download_date"
    GENERIC = "generic"
    HASH_OR_ID = "hash_or_id"
    ALREADY_NORMALIZED = "already_normalized"


@dataclass(frozen=True, slots=True)
class RenamePlanItem:
    """Planned subject-based rename operation without filesystem side effects."""

    source: Path
    target: Path
    reason: str
    original_kind: FilenameKind


def slugify_subject(raw: str) -> str:
    """Convert a folder name or subject string into a lowercase kebab-case slug.

    Falls back to ``"media"`` if the input produces an empty slug after sanitization.
    """
    normalized = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-")
    return slug or "media"


def _extract_stem(filename: str) -> str:
    """Return the filename stem while avoiding misparsing dotted timestamps or app prefixes."""
    basename = filename.replace("\\", "/").rsplit("/", 1)[-1]
    if not basename:
        return ""
    match = _FILE_EXT_RE.search(basename)
    if match is None:
        return basename
    candidate_stem = basename[: match.start()]
    ext = match.group(0)
    # Guard against bare timestamp strings like "2024-05-12 14.30.00" without a real extension
    if ext[1:].isdigit() and _TIME_TRAILING_DIGITS_RE.search(basename):
        return basename
    return candidate_stem


def _strip_copy_suffixes(stem: str) -> tuple[str, list[str]]:
    """Strip common duplicate/copy suffixes from the right side of a stem."""
    stripped_parts: list[str] = []
    current = stem.strip()
    while current:
        match = _COPY_SUFFIX_RE.search(current)
        if match is None:
            break
        stripped_parts.append(match.group(0))
        current = current[: match.start()].rstrip()
    stripped_parts.reverse()
    return current, stripped_parts


def _is_valid_unix_timestamp(stem: str) -> bool:
    """Check whether *stem* represents a plausible 10-digit or 13-digit Unix timestamp."""
    match = _UNIX_TIMESTAMP_RE.match(stem)
    if match is None:
        return False
    digits = match.group(1)
    value = int(digits)
    if len(digits) == 10:
        return _UNIX_SEC_MIN <= value <= _UNIX_SEC_MAX
    return _UNIX_MS_MIN <= value <= _UNIX_MS_MAX


def _looks_like_readable_words(alpha: str) -> bool:
    """Return True if an alphabetic string resembles human-readable words (e.g. CamelCase)."""
    if not alpha:
        return False
    segments = _CAMEL_SEGMENTS_RE.findall(alpha)
    if not segments:
        return False
    # Multiple single-letter fragments indicate random mixed-case IDs
    single_letter_count = sum(1 for seg in segments if len(seg) == 1)
    if len(segments) >= 3 and single_letter_count >= len(segments) / 2:
        return False
    for seg in segments:
        if len(seg) >= 3 and not any(ch in _VOWELS for ch in seg):
            return False
    avg_len = sum(len(seg) for seg in segments) / len(segments)
    return avg_len >= 3.0


def _is_opaque_platform_id(stem: str) -> bool:
    """Detect opaque mixed-case/alphanumeric platform IDs without breaking CamelCase words."""
    if _PLATFORM_NUMERIC_ID_RE.match(stem):
        return True
    if len(stem) < 12 or not _ALNUM_ONLY_RE.match(stem):
        return False

    has_digit = any(ch.isdigit() for ch in stem)
    if not has_digit:
        return False

    # Purely trailing digits after readable words (e.g. SummerBeach2024) are authentic
    trailing_match = re.match(r"^([A-Za-z]+?)(\d+)$", stem)
    if trailing_match is not None:
        alpha_part, digit_part = trailing_match.groups()
        if len(digit_part) <= 6 and _looks_like_readable_words(alpha_part):
            return False
        if not any(ch in _VOWELS for ch in alpha_part):
            return True
        if len(digit_part) >= 7:
            return True

    # Leading 4-digit year followed by readable words (e.g. 2024SummerBeach) is authentic
    leading_year_match = re.match(r"^((?:199\d|20\d{2}))([A-Za-z]+)$", stem)
    if leading_year_match is not None and _looks_like_readable_words(leading_year_match.group(2)):
        return False

    # Digits interleaved with letters (e.g. Fk3a9bZXEAAl2qR, a1b2c3d4e5f6g7h8)
    has_upper = any(ch.isupper() for ch in stem)
    has_lower = any(ch.islower() for ch in stem)
    if has_upper and has_lower:
        return True

    digit_transitions = sum(
        1 for a, b in zip(stem, stem[1:]) if a.isdigit() != b.isdigit()
    )
    return digit_transitions >= 2


def _matches_subject_index(stem: str, subject: str | None) -> int | None:
    """Return the integer index if *stem* matches ``<subject>-<int>``, else None."""
    if not subject or not subject.strip():
        return None
    candidates = {slugify_subject(subject)}
    raw_stripped = subject.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]+", raw_stripped):
        candidates.add(raw_stripped.lower())

    for prefix in candidates:
        match = re.fullmatch(rf"{re.escape(prefix)}-(\d+)", stem, re.IGNORECASE)
        if match is not None:
            return int(match.group(1))
    return None


def classify_filename(filename: str, subject: str | None = None) -> tuple[FilenameKind, str]:
    """Classify a filename into a ``FilenameKind`` with a human-readable reason.

    Args:
        filename: Filename or path string to inspect.
        subject: Optional subject name used to detect ``ALREADY_NORMALIZED`` files.

    Returns:
        A ``(FilenameKind, reason)`` tuple explaining the classification.
    """
    raw_stem = _extract_stem(filename)
    if not raw_stem:
        return FilenameKind.GENERIC, "empty filename stem"

    if _matches_subject_index(raw_stem, subject) is not None:
        slug = slugify_subject(subject or "")
        return (
            FilenameKind.ALREADY_NORMALIZED,
            f"already matches normalized '{slug}-<N>' pattern",
        )

    base_stem, stripped_copy = _strip_copy_suffixes(raw_stem)
    suffix_note = f" (copy suffix {''.join(stripped_copy)!r} ignored)" if stripped_copy else ""
    if not base_stem:
        return FilenameKind.GENERIC, f"generic copy-only stem{suffix_note}"

    # Check both base_stem and base_stem without a trailing small index suffix (e.g. _0, -1)
    no_idx_stem = _INDEX_SUFFIX_RE.sub("", base_stem)
    candidates = (
        (base_stem, no_idx_stem)
        if no_idx_stem and no_idx_stem != base_stem
        else (base_stem,)
    )

    for candidate in candidates:
        if _DEVICE_DATE_PREFIX_RE.match(candidate):
            return FilenameKind.DOWNLOAD_DATE, f"device or app date-stamped filename{suffix_note}"
        if _PURE_DATE_TIME_RE.match(candidate):
            return FilenameKind.DOWNLOAD_DATE, f"date/timestamp filename{suffix_note}"
        if _is_valid_unix_timestamp(candidate):
            return FilenameKind.DOWNLOAD_DATE, f"Unix timestamp filename{suffix_note}"

    if _PURE_DIGITS_RE.match(base_stem):
        return FilenameKind.GENERIC, f"purely numeric stem{suffix_note}"
    if _CAMERA_COUNTER_RE.match(base_stem):
        return FilenameKind.GENERIC, f"generic camera counter stem{suffix_note}"
    if _GENERIC_STEM_RE.match(base_stem):
        return FilenameKind.GENERIC, f"generic browser/OS stem{suffix_note}"

    for candidate in candidates:
        if _UUID_RE.match(candidate):
            return FilenameKind.HASH_OR_ID, f"UUID filename{suffix_note}"
        if _HEX_HASH_RE.match(candidate):
            return FilenameKind.HASH_OR_ID, f"hexadecimal hash filename{suffix_note}"
        if _is_opaque_platform_id(candidate):
            return FilenameKind.HASH_OR_ID, f"opaque platform ID filename{suffix_note}"

    return (
        FilenameKind.AUTHENTIC,
        f"appears to be an authentic or source-descriptive filename{suffix_note}",
    )


def is_authentic_filename(filename: str, subject: str | None = None) -> bool:
    """Return True if *filename* is classified as ``FilenameKind.AUTHENTIC``."""
    kind, _ = classify_filename(filename, subject=subject)
    return kind is FilenameKind.AUTHENTIC


def _safe_mtime(path: Path) -> float:
    """Return file mtime if accessible, or 0.0 for deterministic fallback sorting."""
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _collect_existing_state(
    files: list[Path],
    slug: str,
    existing_dir_entries: Iterable[Path | str] | None = None,
) -> tuple[set[int], set[Path]]:
    """Collect already-used ``<slug>-<N>`` indices and existing filesystem paths."""
    used_indices: set[int] = set()
    existing_paths: set[Path] = set()
    seen_parents: set[Path] = set()

    def _record_entry(entry: Path) -> None:
        existing_paths.add(entry)
        idx = _matches_subject_index(_extract_stem(entry.name), slug)
        if idx is not None:
            used_indices.add(idx)

    for path in files:
        _record_entry(path)
        parent = path.parent
        if parent not in seen_parents:
            seen_parents.add(parent)
            if parent.is_dir():
                try:
                    for child in parent.iterdir():
                        _record_entry(child)
                except OSError:
                    pass

    if existing_dir_entries is not None:
        for raw_entry in existing_dir_entries:
            entry_path = Path(raw_entry)
            if entry_path.parent == Path(".") and seen_parents:
                for parent in seen_parents:
                    _record_entry(parent / entry_path.name)
            else:
                _record_entry(entry_path)

    return used_indices, existing_paths


def plan_renames(
    files: list[Path],
    subject: str,
    include_generic: bool = True,
    include_hashes: bool = True,
    existing_dir_entries: Iterable[Path | str] | None = None,
) -> list[RenamePlanItem]:
    """Build a collision-free rename plan for non-authentic filenames in *files*.

    This function is completely pure and does not rename or modify files on disk.
    """
    if not files:
        return []

    slug = slugify_subject(subject)
    used_indices, existing_paths = _collect_existing_state(
        files, slug, existing_dir_entries=existing_dir_entries
    )

    eligible_kinds = {FilenameKind.DOWNLOAD_DATE}
    if include_generic:
        eligible_kinds.add(FilenameKind.GENERIC)
    if include_hashes:
        eligible_kinds.add(FilenameKind.HASH_OR_ID)

    candidates: list[tuple[Path, FilenameKind, str]] = []
    for path in files:
        kind, reason = classify_filename(path.name, subject=slug)
        if kind in eligible_kinds:
            candidates.append((path, kind, reason))

    candidates.sort(key=lambda item: (_safe_mtime(item[0]), item[0].name.lower()))

    plan: list[RenamePlanItem] = []
    planned_targets: set[Path] = set()
    next_idx = 0

    for source, kind, reason in candidates:
        ext = source.suffix.lower()
        idx = next_idx
        while True:
            if idx not in used_indices:
                target = source.with_name(f"{slug}-{idx}{ext}")
                try:
                    target_exists = target.exists()
                except OSError:
                    target_exists = False
                if (
                    target not in existing_paths
                    and target not in planned_targets
                    and not target_exists
                ):
                    break
            idx += 1

        used_indices.add(idx)
        planned_targets.add(target)
        next_idx = idx + 1
        plan.append(
            RenamePlanItem(
                source=source,
                target=target,
                reason=reason,
                original_kind=kind,
            )
        )

    return plan
