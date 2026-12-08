"""Cryptographic, perceptual, and structural image hashing utilities."""

from __future__ import annotations

import contextlib
import hashlib
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps, ImageStat

IMAGE_EXTENSIONS: set[str] = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".bmp",
    ".tiff",
    ".tif",
    ".gif",
}
VIDEO_EXTENSIONS: set[str] = {
    ".mp4",
    ".webm",
    ".m4v",
    ".mov",
    ".mkv",
    ".avi",
    ".wmv",
    ".flv",
}


def compute_sha256(path: Path, chunk_size: int = 65536) -> str:
    """Compute the hex SHA-256 digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def hamming_distance(hash_a: int, hash_b: int) -> int:
    """Return the bitwise Hamming distance between two integer hashes."""
    return (hash_a ^ hash_b).bit_count()


def _apply_exif_transpose(image: Image.Image) -> tuple[Image.Image, bool]:
    """Apply EXIF orientation transpose if available, reporting if a new image was created."""
    exif_transpose = getattr(ImageOps, "exif_transpose", None)
    if exif_transpose is None:
        return image, False
    transposed = exif_transpose(image)
    if transposed is None:
        return image, False
    return transposed, transposed is not image


def _open_image_for_analysis(
    img_or_path: Path | Image.Image,
) -> tuple[Image.Image, list[Image.Image]]:
    """Return an Image ready for analysis plus any newly opened Image handles to close."""
    if isinstance(img_or_path, Image.Image):
        return img_or_path, []

    raw_img = Image.open(img_or_path)
    to_close: list[Image.Image] = [raw_img]
    try:
        transposed, created = _apply_exif_transpose(raw_img)
    except Exception:
        for handle in to_close:
            handle.close()
        raise
    if created:
        to_close.append(transposed)
    return transposed, to_close


def _close_images(images: list[Image.Image]) -> None:
    """Close owned PIL image handles safely."""
    for img in reversed(images):
        with contextlib.suppress(Exception):
            img.close()


def compute_dhash(image: Image.Image, hash_size: int = 8, flipped: bool = False) -> int:
    """Compute difference hash (dHash) from an open PIL Image."""
    owned: list[Image.Image] = []
    try:
        img = image
        if flipped:
            img = img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            owned.append(img)
        gray = img.convert("L")
        owned.append(gray)
        resized = gray.resize((hash_size + 1, hash_size), Image.Resampling.BILINEAR)
        owned.append(resized)
        pixels = resized.tobytes()
    finally:
        _close_images(owned)

    val = 0
    for row in range(hash_size):
        row_start = row * (hash_size + 1)
        for col in range(hash_size):
            val = (val << 1) | int(pixels[row_start + col] > pixels[row_start + col + 1])
    return val


def compute_dhash_from_path(
    path: Path,
    hash_size: int = 8,
    flipped: bool = False,
) -> int | None:
    """Compute dHash for an image file on disk, returning None on read/decode errors."""
    owned: list[Image.Image] = []
    try:
        img, owned = _open_image_for_analysis(path)
        return compute_dhash(img, hash_size=hash_size, flipped=flipped)
    except Exception:
        return None
    finally:
        _close_images(owned)


def compute_crop_signature(image: Image.Image) -> dict[str, Any] | None:
    """Compute lightweight graphical crop signature (color gamut, luminance range/histogram).

    Enables microsecond pairwise compatibility checking before invoking sliding-window
    cross-correlation.
    """
    if image.width <= 0 or image.height <= 0:
        return None

    owned: list[Image.Image] = []
    try:
        rgb_img = image.convert("RGB")
        owned.append(rgb_img)
        resized = rgb_img.resize((16, 16), Image.Resampling.BILINEAR)
        owned.append(resized)
        raw_bytes = resized.tobytes()
    except Exception:
        return None
    finally:
        _close_images(owned)

    num_pixels = len(raw_bytes) // 3
    if num_pixels == 0:
        return None

    r_total = 0
    g_total = 0
    b_total = 0
    palette_mask = 0
    lum_hist = [0] * 16
    lum_min = 255
    lum_max = 0

    for i in range(0, len(raw_bytes), 3):
        r = raw_bytes[i]
        g = raw_bytes[i + 1]
        b = raw_bytes[i + 2]
        r_total += r
        g_total += g
        b_total += b
        cell = ((r >> 6) << 4) | ((g >> 6) << 2) | (b >> 6)
        palette_mask |= 1 << cell
        lum = int(0.299 * r + 0.587 * g + 0.114 * b)
        if lum < lum_min:
            lum_min = lum
        if lum > lum_max:
            lum_max = lum
        bin_idx = min(15, lum >> 4)
        lum_hist[bin_idx] += 1

    return {
        "mean_rgb": (r_total / num_pixels, g_total / num_pixels, b_total / num_pixels),
        "palette_mask": palette_mask,
        "lum_hist": tuple(h / num_pixels for h in lum_hist),
        "lum_range": (lum_min, lum_max),
    }


def are_graphically_crop_compatible(
    sig_a: dict[str, Any] | None,
    sig_b: dict[str, Any] | None,
) -> bool:
    """Fast graphical feasibility pre-filter for sub-crop matching.

    Rejects dissimilar images in microseconds by verifying luminance range overlap,
    mean color distance, 3D palette gamut containment, and directional luminance
    histogram novelty.
    """
    if not sig_a or not sig_b:
        return False

    min_a, max_a = sig_a["lum_range"]
    min_b, max_b = sig_b["lum_range"]
    if min(max_a, max_b) < max(min_a, min_b) - 15:
        return False

    ra, ga, ba = sig_a["mean_rgb"]
    rb, gb, bb = sig_b["mean_rgb"]
    dist = ((ra - rb) ** 2 + (ga - gb) ** 2 + (ba - bb) ** 2) ** 0.5
    if dist > 165.0:
        return False

    pa = int(sig_a["palette_mask"])
    pb = int(sig_b["palette_mask"])
    shared_bits = (pa & pb).bit_count()
    overlap_a_in_b = shared_bits / max(1, pa.bit_count())
    overlap_b_in_a = shared_bits / max(1, pb.bit_count())

    hist_a = sig_a["lum_hist"]
    hist_b = sig_b["lum_hist"]
    novelty_b_in_a = sum(hb for ha, hb in zip(hist_a, hist_b, strict=True) if ha == 0)
    novelty_a_in_b = sum(ha for ha, hb in zip(hist_a, hist_b, strict=True) if hb == 0)

    b_can_be_subcrop_of_a = overlap_b_in_a >= 0.70 and novelty_b_in_a <= 0.25
    a_can_be_subcrop_of_b = overlap_a_in_b >= 0.70 and novelty_a_in_b <= 0.25
    return b_can_be_subcrop_of_a or a_can_be_subcrop_of_b


def detect_watermark_variant(
    img_or_path_a: Path | Image.Image,
    img_or_path_b: Path | Image.Image,
) -> tuple[bool, str]:
    """Detect if two images are watermark variants and identify the clean original.

    Returns:
        tuple[bool, str]: ``(is_watermark_variant, status)`` where status is
        ``'a_is_clean'``, ``'b_is_clean'``, or a diagnostic rejection reason.
    """
    owned: list[Image.Image] = []
    try:
        try:
            im_a, owned_a = _open_image_for_analysis(img_or_path_a)
            owned.extend(owned_a)
        except Exception:
            return False, "invalid_image_a"

        try:
            im_b, owned_b = _open_image_for_analysis(img_or_path_b)
            owned.extend(owned_b)
        except Exception:
            return False, "invalid_image_b"

        if im_a.width <= 0 or im_a.height <= 0 or im_b.width <= 0 or im_b.height <= 0:
            return False, "invalid_dimensions"

        asp_a = im_a.width / im_a.height
        asp_b = im_b.width / im_b.height
        if abs(asp_a - asp_b) / max(asp_a, asp_b) > 0.035:
            return False, "aspect_mismatch"

        target_dim = min(256.0, float(max(im_a.width, im_a.height)))
        scale = target_dim / max(im_a.width, im_a.height)
        w_s = max(8, int(im_a.width * scale))
        h_s = max(8, int(im_a.height * scale))

        gray_a = im_a.convert("L")
        owned.append(gray_a)
        i_a = gray_a.resize((w_s, h_s), Image.Resampling.BILINEAR)
        owned.append(i_a)

        gray_b = im_b.convert("L")
        owned.append(gray_b)
        i_b = gray_b.resize((w_s, h_s), Image.Resampling.BILINEAR)
        owned.append(i_b)

        diff = ImageChops.difference(i_a, i_b)
        owned.append(diff)
        mask = diff.point(lambda p: 255 if p > 16 else 0)
        owned.append(mask)

        non_zero = int(ImageStat.Stat(mask).sum[0] / 255)
        total_pixels = w_s * h_s
        ratio = non_zero / total_pixels
        bbox = mask.getbbox()

        if not bbox or non_zero < 4 or ratio > 0.15:
            return False, "no_isolated_diff"

        diff_outside = diff.copy()
        owned.append(diff_outside)
        draw_diff = ImageDraw.Draw(diff_outside)
        draw_diff.rectangle(bbox, fill=0)
        outside_mean = ImageStat.Stat(diff_outside).mean[0]
        if outside_mean > 8.0:
            return False, "outside_diff_too_high"

        x0, y0, x1, y1 = bbox
        in_perimeter = (
            (x0 <= 0.35 * w_s and y0 <= 0.35 * h_s)
            or (x1 >= 0.65 * w_s and y0 <= 0.35 * h_s)
            or (x0 <= 0.35 * w_s and y1 >= 0.65 * h_s)
            or (x1 >= 0.65 * w_s and y1 >= 0.65 * h_s)
            or (y1 >= 0.85 * h_s)
            or (y0 <= 0.15 * h_s)
        )
        if not in_perimeter:
            return False, "not_in_perimeter"

        crop_a = i_a.crop(bbox)
        owned.append(crop_a)
        crop_b = i_b.crop(bbox)
        owned.append(crop_b)
        edges_a = crop_a.filter(ImageFilter.FIND_EDGES)
        owned.append(edges_a)
        edges_b = crop_b.filter(ImageFilter.FIND_EDGES)
        owned.append(edges_b)

        edge_a = ImageStat.Stat(edges_a).mean[0]
        edge_b = ImageStat.Stat(edges_b).mean[0]
        std_a = ImageStat.Stat(crop_a).stddev[0]
        std_b = ImageStat.Stat(crop_b).stddev[0]

        score_a = edge_a + std_a
        score_b = edge_b + std_b

        if score_b > score_a * 1.08:
            return True, "a_is_clean"
        if score_a > score_b * 1.08:
            return True, "b_is_clean"

        pix_a = im_a.width * im_a.height
        pix_b = im_b.width * im_b.height
        return True, "a_is_clean" if pix_a >= pix_b else "b_is_clean"
    finally:
        _close_images(owned)


def _check_sub_crop(full_img: Image.Image, crop_img: Image.Image) -> tuple[bool, float]:
    """Slide scaled crop windows across full_img and return (matched, best_mean_diff)."""
    scale_full = 32.0 / max(full_img.width, full_img.height)
    fw = max(8, int(full_img.width * scale_full))
    fh = max(8, int(full_img.height * scale_full))

    gray_full = full_img.convert("L")
    t_full = gray_full.resize((fw, fh), Image.Resampling.BILINEAR)
    gray_full.close()

    rc = crop_img.width / crop_img.height
    best_diff = 255.0

    try:
        crop_gray = crop_img.convert("L")
        try:
            for scale_frac in (1.0, 0.90, 0.85, 0.75, 0.65, 0.60, 0.50, 0.40, 0.35):
                if rc > (fw / fh):
                    bw = int(fw * scale_frac)
                    bh = int(bw / rc)
                else:
                    bh = int(fh * scale_frac)
                    bw = int(bh * rc)

                if bw < 8 or bh < 8 or bw > fw or bh > fh:
                    continue

                t_crop = crop_gray.resize((bw, bh), Image.Resampling.BILINEAR)
                try:
                    for y in range(0, fh - bh + 1, 1):
                        for x in range(0, fw - bw + 1, 1):
                            patch = t_full.crop((x, y, x + bw, y + bh))
                            diff = ImageChops.difference(patch, t_crop)
                            mean_d = ImageStat.Stat(diff).mean[0]
                            patch.close()
                            diff.close()
                            if mean_d < best_diff:
                                best_diff = mean_d
                                if best_diff <= 2.5:
                                    return True, best_diff
                finally:
                    t_crop.close()
        finally:
            crop_gray.close()
    finally:
        t_full.close()

    return (best_diff <= 6.0), best_diff


def _resolve_crop_winner(
    is_crop_b: bool,
    diff_b: float,
    is_crop_a: bool,
    diff_a: float,
    pix_a: int,
    pix_b: int,
) -> str | None:
    """Resolve winner status between A and B when at least one directional crop matches."""
    if is_crop_b and not is_crop_a:
        return "a_is_full_frame"
    if is_crop_a and not is_crop_b:
        return "b_is_full_frame"
    if is_crop_b and is_crop_a:
        if diff_b < diff_a * 0.9:
            return "a_is_full_frame"
        if diff_a < diff_b * 0.9:
            return "b_is_full_frame"
        return "a_is_full_frame" if pix_a >= pix_b else "b_is_full_frame"
    return None


def detect_crop_variant(
    img_or_path_a: Path | Image.Image,
    img_or_path_b: Path | Image.Image,
) -> tuple[bool, str]:
    """Detect if one image is a geometric sub-crop of the other and identify the master.

    Returns:
        tuple[bool, str]: ``(is_crop_variant, status)`` where status is
        ``'a_is_full_frame'``, ``'b_is_full_frame'``, ``'not_a_crop'``, or an error reason.
    """
    owned: list[Image.Image] = []
    try:
        try:
            im_a, owned_a = _open_image_for_analysis(img_or_path_a)
            owned.extend(owned_a)
        except Exception:
            return False, "invalid_image_a"

        try:
            im_b, owned_b = _open_image_for_analysis(img_or_path_b)
            owned.extend(owned_b)
        except Exception:
            return False, "invalid_image_b"

        if im_a.width <= 0 or im_a.height <= 0 or im_b.width <= 0 or im_b.height <= 0:
            return False, "invalid_dimensions"

        pix_a = im_a.width * im_a.height
        pix_b = im_b.width * im_b.height

        is_crop_b, diff_b = _check_sub_crop(im_a, im_b)
        is_crop_a, diff_a = _check_sub_crop(im_b, im_a)
        winner = _resolve_crop_winner(is_crop_b, diff_b, is_crop_a, diff_a, pix_a, pix_b)
        if winner is not None:
            return True, winner

        im_b_flipped = im_b.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        owned.append(im_b_flipped)
        is_crop_b_flip, diff_b_flip = _check_sub_crop(im_a, im_b_flipped)

        im_a_flipped = im_a.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        owned.append(im_a_flipped)
        is_crop_a_flip, diff_a_flip = _check_sub_crop(im_b, im_a_flipped)

        flip_winner = _resolve_crop_winner(
            is_crop_b_flip,
            diff_b_flip,
            is_crop_a_flip,
            diff_a_flip,
            pix_a,
            pix_b,
        )
        if flip_winner is not None:
            return True, flip_winner

        return False, "not_a_crop"
    finally:
        _close_images(owned)


def inspect_image(
    path: Path,
    compute_crop_sig: bool = True,
) -> tuple[int, int, str, int | None, int | None, dict[str, Any] | None]:
    """Open an image once and extract dimensions, format, dHashes, and crop signature.

    Returns ``(0, 0, "", None, None, None)`` without raising if the file is corrupt or unreadable.
    """
    owned: list[Image.Image] = []
    try:
        raw_img = Image.open(path)
        owned.append(raw_img)
        format_name = (raw_img.format or "").upper()
        img, created = _apply_exif_transpose(raw_img)
        if created:
            owned.append(img)

        width, height = img.size
        if width <= 0 or height <= 0:
            return (0, 0, "", None, None, None)

        dhash = compute_dhash(img, flipped=False)
        dhash_flipped = compute_dhash(img, flipped=True)
        crop_sig = compute_crop_signature(img) if compute_crop_sig else None
        return (width, height, format_name, dhash, dhash_flipped, crop_sig)
    except Exception:
        return (0, 0, "", None, None, None)
    finally:
        _close_images(owned)
