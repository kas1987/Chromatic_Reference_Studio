"""Pure-Python glTF 2.0 binary (.glb) clay-only mesh validator.

Zero external 3D dependencies (no trimesh required in .115). Enforces:
  - Valid glTF 2.0 binary container with non-empty POSITION geometry
  - Plausible human bounding-box height: 0.55m <= height_m <= 1.90m
  - Floor grounding tolerance: |min_y| <= 0.05m
  - Untextured clay only: zero images, zero textures, zero TEXCOORD_0
  - If COLOR_0 vertex colors exist, they must be monochrome/uniform neutral clay
"""

from __future__ import annotations

import json
import math
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MIN_HEIGHT_M = 0.55
MAX_HEIGHT_M = 1.90
MAX_FLOOR_OFFSET_M = 0.05
MAX_VCOL_CHROMA_SPREAD = 0.02
MAX_VCOL_STDDEV = 0.02

_GLB_MAGIC = b"glTF"
_CHUNK_JSON = b"JSON"
_CHUNK_BIN = b"BIN\x00"

_COMPONENT_FMT: dict[int, tuple[str, int, float]] = {
    5121: ("B", 1, 255.0),  # UNSIGNED_BYTE
    5123: ("H", 2, 65535.0),  # UNSIGNED_SHORT
    5126: ("f", 4, 1.0),  # FLOAT
}
_TYPE_COUNTS: dict[str, int] = {
    "SCALAR": 1,
    "VEC2": 2,
    "VEC3": 3,
    "VEC4": 4,
}


@dataclass(frozen=True)
class ClayValidationResult:
    """Structured result of the CPU clay-only gate on a .glb file."""

    is_verified: bool
    height_m: float
    min_y_m: float
    width_m: float
    depth_m: float
    vertex_count: int
    has_images: bool
    has_textures: bool
    has_uv: bool
    has_vertex_colors: bool
    vertex_colors_uniform_clay: bool
    reasons: tuple[str, ...]
    confidence_tier: str


def _parse_glb(data: bytes) -> tuple[dict[str, Any], bytes]:
    if len(data) < 20:
        raise ValueError("File too small to be a valid .glb")
    magic, version, total_len = struct.unpack_from("<4sII", data, 0)
    if magic != _GLB_MAGIC or version != 2:
        raise ValueError(f"Unsupported glTF header: magic={magic!r}, version={version}")
    if total_len != len(data):
        raise ValueError("Truncated .glb payload")

    offset = 12
    gltf_json: dict[str, Any] | None = None
    bin_chunk = b""

    while offset + 8 <= total_len:
        chunk_len, chunk_type = struct.unpack_from("<I4s", data, offset)
        offset += 8
        chunk_end = offset + chunk_len
        if chunk_len % 4 or chunk_end > total_len:
            raise ValueError("Truncated .glb chunk")
        if chunk_type == _CHUNK_JSON and gltf_json is None:
            gltf_json = json.loads(data[offset:chunk_end].decode("utf-8"))
        elif chunk_type == _CHUNK_BIN and not bin_chunk:
            bin_chunk = data[offset:chunk_end]
        offset = chunk_end

    if offset != total_len or not isinstance(gltf_json, dict):
        raise ValueError("Invalid GLB JSON chunk")
    if gltf_json.get("asset", {}).get("version") != "2.0":
        raise ValueError("Invalid glTF asset version")
    buffers = gltf_json.get("buffers", [])
    if len(buffers) != 1 or "uri" in buffers[0]:
        raise ValueError("Expected a single embedded buffer")
    length = buffers[0]["byteLength"]
    if not 0 < length <= len(bin_chunk) <= length + 3:
        raise ValueError("Invalid GLB buffer length")
    bin_chunk = bin_chunk[:length]
    return gltf_json, bin_chunk


def _accessor(gltf, binary, index, *, color=False):
    """Bounds-check a tightly packed or interleaved accessor before decoding."""
    if type(index) is not int or index < 0:
        raise ValueError("Invalid accessor index")
    acc = gltf["accessors"][index]
    view = acc["bufferView"]
    if type(view) is not int or view < 0 or "sparse" in acc:
        raise ValueError("Invalid or unsupported accessor")
    bv = gltf["bufferViews"][view]
    if bv["buffer"] != 0 or acc["type"] not in (("VEC3", "VEC4") if color else ("VEC3",)):
        raise ValueError("Invalid vertex format")
    if not color and acc["componentType"] != 5126:
        raise ValueError("POSITION requires floats")
    fmt, size, scale = _COMPONENT_FMT[acc["componentType"]]
    components = _TYPE_COUNTS[acc["type"]]
    count = acc["count"]
    length = bv["byteLength"]
    start = bv.get("byteOffset", 0)
    offset = acc.get("byteOffset", 0)
    elem_size = size * components
    stride = bv.get("byteStride", elem_size)
    if (
        count < 1
        or min(start, offset) < 0
        or stride < elem_size
        or start + length > len(binary)
        or offset + (count - 1) * stride + elem_size > length
    ):
        raise ValueError("Vertex buffer out of bounds")
    unpack = struct.Struct(f"<{components}{fmt}").unpack_from
    for i in range(count):
        values = unpack(binary, start + offset + i * stride)
        if not all(math.isfinite(v) for v in values):
            raise ValueError("Non-finite vertex data")
        yield tuple(v / scale for v in values)


def _check_uniform_clay_colors(
    gltf: dict[str, Any], bin_chunk: bytes, accessor_idx: int
) -> tuple[bool, str | None]:
    lum_samples: list[float] = []
    for values in _accessor(gltf, bin_chunk, accessor_idx, color=True):
        if not all(0 <= v <= 1 for v in values):
            return False, "COLOR_0 outside normalized range"
        r, g, b = values[:3]
        if max(r, g, b) - min(r, g, b) > MAX_VCOL_CHROMA_SPREAD:
            return False, "COLOR_0 contains non-monochrome chromatic vertex colors"
        lum_samples.append((r + g + b) / 3.0)

    if len(lum_samples) > 1:
        mean = sum(lum_samples) / len(lum_samples)
        var = sum((x - mean) ** 2 for x in lum_samples) / len(lum_samples)
        if math.sqrt(var) > MAX_VCOL_STDDEV:
            return False, "COLOR_0 brightness varies across mesh (non-uniform clay)"
    return True, None


def validate_clay_glb(glb_path: str | Path) -> ClayValidationResult:
    """Run CPU clay-only & grounding checks on a static .glb mesh."""
    path = Path(glb_path)
    try:
        gltf, bin_chunk = _parse_glb(path.read_bytes())
        return _validate_geometry(gltf, bin_chunk)
    except (
        OSError,
        ValueError,
        TypeError,
        IndexError,
        KeyError,
        AttributeError,
        OverflowError,
        struct.error,
        RecursionError,
    ) as exc:
        return ClayValidationResult(
            is_verified=False,
            height_m=0.0,
            min_y_m=0.0,
            width_m=0.0,
            depth_m=0.0,
            vertex_count=0,
            has_images=False,
            has_textures=False,
            has_uv=False,
            has_vertex_colors=False,
            vertex_colors_uniform_clay=True,
            reasons=(f"invalid glb: {exc}",),
            confidence_tier="abstained",
        )


def _validate_geometry(gltf: dict[str, Any], bin_chunk: bytes) -> ClayValidationResult:
    reasons: list[str] = []
    has_images = bool(gltf.get("images"))
    has_textures = bool(gltf.get("textures"))
    has_uv = False
    has_vcol = False
    vcol_uniform = True

    if has_images:
        reasons.append("mesh embeds images")
    if has_textures:
        reasons.append("mesh defines textures")

    accessors = gltf.get("accessors", [])
    mins: list[list[float]] = []
    maxs: list[list[float]] = []
    vertex_count = 0

    for mesh in gltf.get("meshes", []):
        for prim in mesh.get("primitives", []):
            attrs = prim.get("attributes", {})
            if any(k.startswith("TEXCOORD_") for k in attrs):
                has_uv = True
            if any(k.startswith("COLOR_") and k != "COLOR_0" for k in attrs):
                reasons.append("Unsupported extra vertex color set")
            if "COLOR_0" in attrs:
                has_vcol = True
                ok_clay, vcol_err = _check_uniform_clay_colors(gltf, bin_chunk, attrs["COLOR_0"])
                if not ok_clay:
                    vcol_uniform = False
                    if vcol_err:
                        reasons.append(vcol_err)
            pos_idx = attrs["POSITION"]
            # Compute bounds from the vertices. Accessor metadata alone is not evidence.
            low, high = [math.inf] * 3, [-math.inf] * 3
            for vertex in _accessor(gltf, bin_chunk, pos_idx):
                vertex_count += 1
                for axis, v in enumerate(vertex):
                    low[axis] = min(low[axis], v)
                    high[axis] = max(high[axis], v)
            if "COLOR_0" in attrs and (
                accessors[attrs["COLOR_0"]]["count"] != accessors[pos_idx]["count"]
            ):
                reasons.append("Mismatched vertex color count")
            mins.append(low)
            maxs.append(high)

    if has_uv:
        reasons.append("mesh has UV texture coordinates (TEXCOORD_0)")

    if not mins or not maxs or vertex_count <= 0:
        reasons.append("mesh has no valid POSITION bounding box")
        return ClayValidationResult(
            is_verified=False,
            height_m=0.0,
            min_y_m=0.0,
            width_m=0.0,
            depth_m=0.0,
            vertex_count=vertex_count,
            has_images=has_images,
            has_textures=has_textures,
            has_uv=has_uv,
            has_vertex_colors=has_vcol,
            vertex_colors_uniform_clay=vcol_uniform,
            reasons=tuple(reasons),
            confidence_tier="low",
        )

    min_x = min(m[0] for m in mins)
    max_x = max(m[0] for m in maxs)
    min_y = min(m[1] for m in mins)
    max_y = max(m[1] for m in maxs)
    min_z = min(m[2] for m in mins)
    max_z = max(m[2] for m in maxs)

    width_m = round(max_x - min_x, 4)
    height_m = round(max_y - min_y, 4)
    depth_m = round(max_z - min_z, 4)

    if not (MIN_HEIGHT_M <= height_m <= MAX_HEIGHT_M):
        reasons.append(
            f"height_m {height_m:.3f}m outside [{MIN_HEIGHT_M:.2f}m, {MAX_HEIGHT_M:.2f}m]"
        )
    if abs(min_y) > MAX_FLOOR_OFFSET_M + 1e-7:
        reasons.append(f"floor offset |min_y|={abs(min_y):.4f}m exceeds {MAX_FLOOR_OFFSET_M:.2f}m")

    is_verified = len(reasons) == 0
    return ClayValidationResult(
        is_verified=is_verified,
        height_m=height_m,
        min_y_m=round(min_y, 4),
        width_m=width_m,
        depth_m=depth_m,
        vertex_count=vertex_count,
        has_images=has_images,
        has_textures=has_textures,
        has_uv=has_uv,
        has_vertex_colors=has_vcol,
        vertex_colors_uniform_clay=vcol_uniform,
        reasons=tuple(reasons),
        confidence_tier="high" if is_verified else "low",
    )
