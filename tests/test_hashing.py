"""Tests for cryptographic, perceptual, watermark, and crop hashing utilities."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from toolkit.media_dedup.hashing import (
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


def _make_textured_image(width: int = 320, height: int = 240, seed_offset: int = 0) -> Image.Image:
    """Synthesize a rich multi-region textured gradient image for perceptual testing."""
    img = Image.new("RGB", (width, height))
    pixels = img.load()
    assert pixels is not None
    for y in range(height):
        for x in range(width):
            r = (x * 255 // max(1, width - 1) + seed_offset) % 256
            g = (y * 255 // max(1, height - 1) + (x ^ y) % 64) % 256
            b = ((x * 3 + y * 5 + seed_offset) % 256)
            pixels[x, y] = (r, g, b)

    draw = ImageDraw.Draw(img)
    draw.rectangle(
        [width // 8, height // 8, width // 3, height // 2],
        fill=(210, 60, 40),
        outline=(20, 20, 20),
        width=3,
    )
    draw.ellipse(
        [width // 2, height // 4, int(width * 0.85), int(height * 0.75)],
        fill=(40, 180, 220),
        outline=(250, 240, 120),
        width=3,
    )
    draw.polygon(
        [
            (width // 4, int(height * 0.85)),
            (width // 2, int(height * 0.55)),
            (int(width * 0.7), int(height * 0.9)),
        ],
        fill=(30, 140, 70),
    )
    return img


def _make_unrelated_image(width: int = 320, height: int = 240) -> Image.Image:
    """Synthesize a visually distinct high-contrast checkerboard/stripe image."""
    img = Image.new("RGB", (width, height))
    pixels = img.load()
    assert pixels is not None
    for y in range(height):
        for x in range(width):
            if ((x // 24) + (y // 24)) % 2 == 0:
                pixels[x, y] = (250, 250, 250)
            else:
                pixels[x, y] = (10, 10, 10)
    return img


def test_compute_sha256_and_hamming_distance(tmp_path: Path) -> None:
    file_a = tmp_path / "a.bin"
    file_b = tmp_path / "b.bin"
    payload = b"media-dedup-sha256-payload" * 100
    file_a.write_bytes(payload)
    file_b.write_bytes(payload + b"!")

    digest_a = compute_sha256(file_a)
    digest_b = compute_sha256(file_b)
    assert len(digest_a) == 64
    assert digest_a == compute_sha256(file_a)
    assert digest_a != digest_b

    assert hamming_distance(0b1010, 0b1010) == 0
    assert hamming_distance(0b1010, 0b0101) == 4
    assert hamming_distance(0xFFFFFFFFFFFFFFFF, 0) == 64


def test_compute_dhash_identical_resized_and_flipped(tmp_path: Path) -> None:
    master = _make_textured_image(320, 240)
    assert compute_dhash(master) == compute_dhash(master)
    assert hamming_distance(compute_dhash(master), compute_dhash(master)) == 0

    # Resize + JPEG recompress should remain perceptually very close
    resized = master.resize((160, 120), Image.Resampling.LANCZOS)
    jpeg_path = tmp_path / "recompressed.jpg"
    resized.save(jpeg_path, format="JPEG", quality=80)
    recompressed_hash = compute_dhash_from_path(jpeg_path)
    assert recompressed_hash is not None
    assert hamming_distance(compute_dhash(master), recompressed_hash) <= 4

    # Horizontally flipped image matches flipped=True dHash
    mirrored = master.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    assert hamming_distance(compute_dhash(master), compute_dhash(mirrored, flipped=True)) <= 2

    # Corrupt path returns None safely
    bad_path = tmp_path / "corrupt.jpg"
    bad_path.write_bytes(b"not-an-image")
    assert compute_dhash_from_path(bad_path) is None


def test_detect_watermark_variant_identifies_clean_and_rejects_unrelated() -> None:
    clean = _make_textured_image(320, 240)
    watermarked = clean.copy()
    draw = ImageDraw.Draw(watermarked)
    # Draw high-contrast watermark box + stripes in the bottom-right corner
    draw.rectangle([235, 198, 314, 234], fill=(255, 255, 255), outline=(0, 0, 0), width=2)
    for offset in range(242, 310, 8):
        draw.line([(offset, 204), (offset, 228)], fill=(0, 0, 0), width=2)

    is_wm, status = detect_watermark_variant(clean, watermarked)
    assert is_wm is True
    assert status == "a_is_clean"

    is_wm_rev, status_rev = detect_watermark_variant(watermarked, clean)
    assert is_wm_rev is True
    assert status_rev == "b_is_clean"

    unrelated = _make_unrelated_image(320, 240)
    is_wm_unrelated, reason = detect_watermark_variant(clean, unrelated)
    assert is_wm_unrelated is False
    assert reason in {"no_isolated_diff", "outside_diff_too_high"}


def test_detect_watermark_variant_invalid_inputs(tmp_path: Path) -> None:
    clean = _make_textured_image(200, 150)
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"corrupt")

    assert detect_watermark_variant(bad, clean) == (False, "invalid_image_a")
    assert detect_watermark_variant(clean, bad) == (False, "invalid_image_b")

    wide = _make_textured_image(400, 100)
    assert detect_watermark_variant(clean, wide) == (False, "aspect_mismatch")


def test_crop_signature_and_detect_crop_variant() -> None:
    full = _make_textured_image(400, 300)
    # 65% central/upper-left sub-crop of the full-frame master
    crop_box = (40, 30, 40 + int(400 * 0.65), 30 + int(300 * 0.65))
    subcrop = full.crop(crop_box)

    sig_full = compute_crop_signature(full)
    sig_crop = compute_crop_signature(subcrop)
    assert sig_full is not None
    assert sig_crop is not None
    assert are_graphically_crop_compatible(sig_full, sig_crop) is True

    is_crop, status = detect_crop_variant(full, subcrop)
    assert is_crop is True
    assert status == "a_is_full_frame"

    is_crop_rev, status_rev = detect_crop_variant(subcrop, full)
    assert is_crop_rev is True
    assert status_rev == "b_is_full_frame"

    unrelated = _make_unrelated_image(200, 150)
    is_crop_unrel, reason = detect_crop_variant(full, unrelated)
    assert is_crop_unrel is False
    assert reason == "not_a_crop"


def test_inspect_image_valid_and_corrupt_guarded_failure(tmp_path: Path) -> None:
    valid_path = tmp_path / "valid.png"
    _make_textured_image(128, 96).save(valid_path, format="PNG")

    width, height, fmt, dhash, dhash_flipped, crop_sig = inspect_image(valid_path)
    assert (width, height) == (128, 96)
    assert fmt == "PNG"
    assert isinstance(dhash, int)
    assert isinstance(dhash_flipped, int)
    assert crop_sig is not None

    corrupt_path = tmp_path / "corrupt.jpg"
    corrupt_path.write_bytes(b"\x00\x01\x02not-valid-image-bytes")
    assert inspect_image(corrupt_path) == (0, 0, "", None, None, None)

    missing_path = tmp_path / "does_not_exist.png"
    assert inspect_image(missing_path) == (0, 0, "", None, None, None)
