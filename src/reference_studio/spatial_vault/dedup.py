"""Deterministic 64-bit dHash utilities for 16-bit and 8-bit depth maps."""

from __future__ import annotations

import re
from pathlib import Path

from PIL import Image

DEFAULT_DHASH_THRESHOLD = 4


def compute_depth_dhash(image_path: str | Path) -> str:
    """Compute a 16-char lowercase hex 64-bit dHash from a 16-bit or 8-bit depth PNG."""
    path = Path(image_path)
    with Image.open(path) as img:
        if img.mode in ("I;16", "I;16B", "I;16L", "I"):
            # Normalize 16-bit unsigned depth down to 8-bit grayscale deterministically.
            img_8 = img.point(lambda v: v * (1.0 / 256.0)).convert("L")
        else:
            img_8 = img.convert("L")
        resized = img_8.resize((9, 8), Image.Resampling.BILINEAR)
        get_data = getattr(resized, "get_flattened_data", resized.getdata)
        pixels = list(get_data())

    bits = 0
    for row in range(8):
        row_start = row * 9
        for col in range(8):
            left = pixels[row_start + col]
            right = pixels[row_start + col + 1]
            bits = (bits << 1) | (1 if right > left else 0)
    return f"{bits:016x}"


def dhash_hamming(hash_a: str, hash_b: str) -> int:
    """Return Hamming distance between two 16-char hex 64-bit dHash strings."""
    if not all(re.fullmatch(r"[0-9a-fA-F]{16}", h) for h in (hash_a, hash_b)):
        raise ValueError("Expected a 64-bit hexadecimal dHash")
    return (int(hash_a, 16) ^ int(hash_b, 16)).bit_count()
