"""Act-Depth Review engine, mounted :8199 routes, and `ref-studio act-depth` CLI."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib
import json
import os
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aiohttp import web
from PIL import Image, ImageDraw, ImageFilter, ImageOps

# Triage extras — keep optional so :8199 Act-Depth HTML/API routes still mount
# when opencv/numpy are not installed (map-metric helpers raise on use).
# NumPy and OpenCV are independent: tensor conversion needs only NumPy.
try:
    import numpy as np
except ImportError:  # pragma: no cover - exercised when triage extra is absent
    np = None  # type: ignore[assignment]
try:
    import cv2
except ImportError:  # pragma: no cover - exercised when triage extra is absent
    cv2 = None  # type: ignore[assignment]

from .acts import CANONICAL_ACTS, normalize_act_bucket
from .library import ReferenceLibrary, default_ref_lib_root
from .organize import (
    _join_map_rel,
    _resolve_map_scope,
    generate_outline_image,
    map_relative_paths,
    outline_relative_path,
)
from .path_guard import (
    PathTraversalError,
    is_loopback_remote,
    safe_child,
    safe_output_path,
    validate_relative_path,
)
from .route_helpers import (
    ALLOWED_IMAGE_EXTENSIONS,
    already_registered,
    error_response_for,
    parse_json_object,
)

WEB_DIR = Path(__file__).resolve().parent / "web"

DEFAULT_ROUTER_STATUS_URL = "http://127.0.0.1:8795/status"
DEFAULT_ROUTER_TIMEOUT_S = 1.5
BLOCKED_HOLDERS: frozenset[str] = frozenset({"lmstudio", "ollama", "mixed"})
_FALLBACK_MAP_EXTS: tuple[str, ...] = (".png", ".jpg", ".jpeg", ".webp")


def _default_storyboard_root() -> Path:
    env_root = os.environ.get("STORYBOARD_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser().resolve()
    return (Path(__file__).resolve().parents[2] / "data" / "storyboards").resolve()


def _default_comfy_art_root() -> Path:
    env_root = os.environ.get("COMFY_ART_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser().resolve()
    anchor = Path(__file__).resolve().anchor or "D:\\"
    return (Path(anchor) / ".000_CUI" / "ComfyUI-Art").resolve()


class GpuTurnBlockedError(RuntimeError):
    """Raised when Chromatic_Router reports another workload holds or blocks the GPU."""

    def __init__(self, message: str, *, status: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status = status or {}


def _confidence(
    value: float | None,
    *,
    confidence: str,
    reliable: bool,
    source: str,
) -> dict[str, Any]:
    if confidence == "abstained":
        return {
            "value": None,
            "confidence": "abstained",
            "reliable": False,
            "source": source,
        }
    return {
        "value": round(float(value), 4) if value is not None else None,
        "confidence": confidence,
        "reliable": reliable,
        "source": source,
    }


def _require_numpy() -> Any:
    if np is None:
        raise ModuleNotFoundError(
            "numpy is required for image tensor conversion; "
            "install with: uv sync --extra triage"
        )
    return np


def _require_cv_stack() -> tuple[Any, Any]:
    if cv2 is None or np is None:
        raise ModuleNotFoundError(
            "opencv-python-headless and numpy are required for map metrics; "
            "install with: uv sync --extra triage"
        )
    return cv2, np


def _read_gray(path: Path) -> Any | None:
    _, numpy = _require_cv_stack()
    if not path.is_file():
        return None
    try:
        with Image.open(path) as opened:
            arr = numpy.asarray(opened.convert("L"), dtype=numpy.float32)
        if arr.size == 0:
            return None
        return arr
    except OSError:
        return None


def _map_metrics(gray: Any) -> dict[str, float]:
    opencv, numpy = _require_cv_stack()
    lap = opencv.Laplacian(gray, opencv.CV_32F)
    lap_var = float(numpy.var(lap))
    std = float(numpy.std(gray))
    p10, p50, p90 = [float(x) for x in numpy.percentile(gray, [10, 50, 90])]
    return {
        "laplacian_var": round(lap_var, 3),
        "std": round(std, 3),
        "p10": round(p10, 3),
        "p50": round(p50, 3),
        "p90": round(p90, 3),
        "dynamic_range": round(p90 - p10, 3),
        "mean": round(float(numpy.mean(gray)), 3),
    }


def _outline_edge_density(gray: Any) -> float:
    opencv, numpy = _require_cv_stack()
    gx = opencv.Sobel(gray, opencv.CV_32F, 1, 0, ksize=3)
    gy = opencv.Sobel(gray, opencv.CV_32F, 0, 1, ksize=3)
    mag = numpy.hypot(gx, gy)
    thresh = float(numpy.percentile(mag, 92))
    return round(float(numpy.mean(mag > max(8.0, thresh)) * 100.0), 4)


def find_existing_maps(root: Path, plate_rel: str | Path) -> tuple[str, str]:
    """O(1) check for existing pose and depth sidecar files for `plate_rel`."""
    subdir, key = _resolve_map_scope(plate_rel)

    def _probe(kind: str) -> str:
        candidates = [_join_map_rel(kind, subdir, key)]
        if subdir and not subdir.startswith("shoots/"):
            candidates.append(_join_map_rel(kind, "", key))
        for expected_rel in candidates:
            expected = safe_output_path(root, expected_rel)
            if expected.is_file():
                return expected_rel
            base = expected.with_suffix("")
            for ext in _FALLBACK_MAP_EXTS[1:]:
                alt = base.with_suffix(ext)
                if alt.is_file():
                    return alt.relative_to(root).as_posix()
        return ""

    return _probe("pose"), _probe("depth")


@dataclass
class PlateRecord:
    """In-memory plate record enriched with CPU map metrics and anomaly flags."""

    record_id: str
    shoot_key: str
    album_id: str
    act_group: str
    visual_act: str
    plate_rel: str
    paths: dict[str, str]
    tags: list[str]
    lanes: list[str]
    beat_id: str = ""
    surface_stage: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)


def _load_arc_lanes(
    shoot_key: str,
    *,
    storyboard_root: Path | None = None,
) -> tuple[list[str], str, list[str]]:
    root = storyboard_root or _default_storyboard_root()
    arc_path = safe_output_path(root, f"arcs/{shoot_key}.json")
    if not arc_path.is_file():
        return [], "", []
    try:
        arc = json.loads(arc_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [], "", []
    lanes = [str(x).strip() for x in arc.get("lanes", []) if str(x).strip()]
    title = str(arc.get("title", "") or "")
    tags = [str(x).strip() for x in lanes if x not in CANONICAL_ACTS]
    return lanes, title, tags


def _load_storyboard_beats(
    shoot_key: str,
    *,
    storyboard_root: Path | None = None,
) -> dict[str, dict[str, str]]:
    root = storyboard_root or _default_storyboard_root()
    sb = safe_output_path(root, f"{shoot_key}/storyboard_shots.json")
    if not sb.is_file():
        return {}
    try:
        data = json.loads(sb.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    out: dict[str, dict[str, str]] = {}
    for shot in data.get("shots", []):
        raw = (shot.get("previews") or {}).get("raw_frame") or ""
        stem = Path(str(raw)).stem if raw else ""
        if not stem:
            continue
        out[stem] = {
            "beat_id": str(shot.get("beat_id", "")),
            "surface_stage": str(shot.get("surface_layer") or shot.get("surface_stage") or ""),
            "action": str(shot.get("action", "")),
        }
    return out


def load_shoot_plates(
    library_root: Path,
    *,
    shoot_keys: set[str] | None = None,
    storyboard_root: Path | None = None,
) -> list[PlateRecord]:
    """Load shoot plates from `reference_library.db` and resolve map paths on disk."""
    base = Path(library_root).resolve()
    db_path = safe_output_path(base, "reference_library.db")
    if not db_path.is_file():
        raise FileNotFoundError(f"reference_library.db missing: {db_path}")

    conn = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        sql = "SELECT * FROM shoot_plates"
        params: tuple[Any, ...] = ()
        if shoot_keys:
            placeholders = ",".join("?" for _ in shoot_keys)
            sql += f" WHERE shoot_key IN ({placeholders})"
            params = tuple(sorted(shoot_keys))
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()

    records: list[PlateRecord] = []
    beat_index: dict[str, dict[str, dict[str, str]]] = {}

    for row in rows:
        shoot_key = str(row["shoot_key"])
        plate_rel = str(row["plate_file"] or "").replace("\\", "/")
        if not plate_rel:
            continue
        safe_child(base, shoot_key)
        safe_output_path(base, plate_rel)
        stem = Path(plate_rel).stem
        if shoot_key not in beat_index:
            beat_index[shoot_key] = _load_storyboard_beats(
                shoot_key, storyboard_root=storyboard_root
            )
        beat_meta = beat_index[shoot_key].get(stem, {})

        pose_rel = str(row["pose_file"] or "").strip()
        depth_rel = str(row["depth_file"] or "").strip()
        outline_rel = str(row["outline_file"] or "").strip()
        pose_disk, depth_disk = find_existing_maps(base, plate_rel)
        if not pose_rel and pose_disk:
            pose_rel = pose_disk
        if not depth_rel and depth_disk:
            depth_rel = depth_disk
        if not outline_rel:
            outline_candidate = outline_relative_path(plate_rel)
            if safe_output_path(base, outline_candidate).is_file():
                outline_rel = outline_candidate

        try:
            tags = json.loads(row["tags_json"] or "[]")
            if not isinstance(tags, list):
                tags = []
        except (TypeError, json.JSONDecodeError):
            tags = []
        tags = [str(t).strip() for t in tags if str(t).strip()]

        raw_act = str(row["act_group"] or "").strip()
        act_group = (
            raw_act
            if raw_act in CANONICAL_ACTS
            else (normalize_act_bucket(raw_act, tags) or "body_only")
        )
        lanes, _title, lane_tags = _load_arc_lanes(shoot_key, storyboard_root=storyboard_root)
        all_tags = sorted(set(tags + lane_tags))

        raw_abs = ""
        try:
            raw_cand, _ = validate_relative_path(plate_rel, base)
            if raw_cand.is_file():
                raw_abs = str(raw_cand)
        except (PathTraversalError, ValueError):
            raw_abs = ""

        records.append(
            PlateRecord(
                record_id=f"{shoot_key}/{stem}",
                shoot_key=shoot_key,
                album_id=str(row["album_id"] or ""),
                act_group=act_group,
                visual_act=str(row["visual_act"] or ""),
                plate_rel=plate_rel,
                paths={
                    "raw": raw_abs,
                    "pose": pose_rel,
                    "depth": depth_rel,
                    "outline": outline_rel,
                },
                tags=all_tags,
                lanes=lanes,
                beat_id=beat_meta.get("beat_id", ""),
                surface_stage=beat_meta.get("surface_stage", ""),
            )
        )
    return records


def score_plate_maps(
    library_root: Path,
    record: PlateRecord,
) -> PlateRecord:
    """Attach CPU depth/outline metrics and absence flags to one plate record."""
    base = Path(library_root).resolve()
    raw_path_str = record.paths.get("raw", "")
    raw_path = Path(raw_path_str) if raw_path_str else None
    raw_gray = _read_gray(raw_path) if (raw_path and raw_path.is_file()) else None
    if raw_gray is not None:
        rm = _map_metrics(raw_gray)
        record.metrics["raw"] = rm
        record.metrics["raw"]["laplacian_var"] = _confidence(
            rm["laplacian_var"],
            confidence="high",
            reliable=True,
            source="cpu_laplacian",
        )

    depth_rel = record.paths.get("depth", "")
    depth_path = safe_output_path(base, depth_rel) if depth_rel else None
    depth_gray = _read_gray(depth_path) if depth_path else None
    if depth_gray is None:
        if "missing_depth" not in record.flags:
            record.flags.append("missing_depth")
        record.metrics["depth"] = _confidence(
            None, confidence="abstained", reliable=False, source="missing_file"
        )
    else:
        dm = _map_metrics(depth_gray)
        record.metrics["depth"] = {
            k: _confidence(
                v,
                confidence="medium",
                reliable=True,
                source="cpu_laplacian" if k == "laplacian_var" else "cpu_depth_map",
            )
            for k, v in dm.items()
        }

    outline_rel = record.paths.get("outline", "")
    outline_path = safe_output_path(base, outline_rel) if outline_rel else None
    outline_gray = _read_gray(outline_path) if outline_path else None
    if outline_gray is None:
        if "missing_outline" not in record.flags:
            record.flags.append("missing_outline")
        record.metrics["outline"] = _confidence(
            None, confidence="abstained", reliable=False, source="missing_file"
        )
    else:
        om = _map_metrics(outline_gray)
        edge = _outline_edge_density(outline_gray)
        record.metrics["outline"] = {
            k: _confidence(v, confidence="medium", reliable=True, source="cpu_outline_map")
            for k, v in om.items()
        }
        record.metrics["outline"]["edge_density_pct"] = _confidence(
            edge, confidence="medium", reliable=True, source="cpu_sobel_edges"
        )
    return record


extract_metrics_and_flags = score_plate_maps


def _metric_value(metrics: dict[str, Any], section: str, key: str) -> float | None:
    block = metrics.get(section)
    if not isinstance(block, dict):
        return None
    entry = block.get(key)
    if isinstance(entry, dict):
        val = entry.get("value")
        return float(val) if val is not None else None
    return float(entry) if entry is not None else None


def apply_cohort_outliers(records: list[PlateRecord]) -> None:
    """Flag per-act-group depth/outline z-score outliers (|z| >= 2.0)."""
    by_act: dict[str, list[PlateRecord]] = defaultdict(list)
    for rec in records:
        by_act[rec.act_group].append(rec)

    for act, group in by_act.items():
        depth_dyn: list[tuple[PlateRecord, float]] = []
        outline_edge: list[tuple[PlateRecord, float]] = []
        for rec in group:
            d = _metric_value(rec.metrics, "depth", "dynamic_range")
            if d is not None:
                depth_dyn.append((rec, d))
            e = _metric_value(rec.metrics, "outline", "edge_density_pct")
            if e is not None:
                outline_edge.append((rec, e))

        def _zscore(
            items: list[tuple[PlateRecord, float]],
            flag_low: str,
            flag_high: str,
            *,
            act_name: str = act,
        ) -> None:
            if len(items) < 5:
                return
            vals = [v for _, v in items]
            mu = statistics.mean(vals)
            sigma = statistics.pstdev(vals) if len(vals) > 1 else 0.0
            if sigma <= 1e-6:
                return
            for rec, v in items:
                z = (v - mu) / sigma
                rec.metrics.setdefault("cohort", {})[f"{act_name}_z"] = round(z, 3)
                if z <= -2.0 and flag_low not in rec.flags:
                    rec.flags.append(flag_low)
                elif z >= 2.0 and flag_high not in rec.flags:
                    rec.flags.append(flag_high)

        _zscore(depth_dyn, "depth_outlier_flat", "depth_outlier_busy")
        _zscore(outline_edge, "outline_outlier_sparse", "outline_outlier_noisy")


def build_album_uniqueness(records: list[PlateRecord]) -> dict[str, dict[str, Any]]:
    """Score each shoot by rare lanes/tags vs the ingested cohort."""
    lane_counts: Counter[str] = Counter()
    tag_counts: Counter[str] = Counter()
    visual_act_counts: Counter[str] = Counter()
    shoot_lanes: dict[str, list[str]] = {}
    shoot_tags: dict[str, set[str]] = defaultdict(set)
    shoot_visual: dict[str, set[str]] = defaultdict(set)

    for rec in records:
        if rec.shoot_key not in shoot_lanes and rec.lanes:
            shoot_lanes[rec.shoot_key] = rec.lanes
        for lane in rec.lanes:
            lane_counts[lane] += 1
        for tag in rec.tags:
            tag_counts[tag] += 1
            shoot_tags[rec.shoot_key].add(tag)
        if rec.visual_act.strip():
            visual_act_counts[rec.visual_act] += 1
            shoot_visual[rec.shoot_key].add(rec.visual_act)

    all_shoots = sorted({r.shoot_key for r in records})
    total_shoots = max(1, len(all_shoots))
    out: dict[str, dict[str, Any]] = {}
    for shoot_key in all_shoots:
        tokens = sorted(
            set(shoot_lanes.get(shoot_key, [])) | shoot_tags[shoot_key] | shoot_visual[shoot_key]
        )
        if not tokens:
            out[shoot_key] = {
                "uniqueness_score": 0.0,
                "rare_lanes": [],
                "rare_tags": [],
                "confidence": "abstained",
            }
            continue
        rare_lanes: list[str] = []
        rare_tags: list[str] = []
        score = 0.0
        for token in tokens:
            freq = max(
                lane_counts[token] / float(total_shoots),
                tag_counts[token] / float(total_shoots),
                visual_act_counts[token] / float(max(1, len(records))),
            )
            if token in shoot_lanes.get(shoot_key, []):
                if freq <= 0.20:
                    rare_lanes.append(token)
            elif freq <= 0.12:
                rare_tags.append(token)
            score += 1.0 - min(1.0, freq * 2.5)
        score = round(score / max(1, len(tokens)), 3)
        out[shoot_key] = {
            "uniqueness_score": score,
            "rare_lanes": sorted(set(rare_lanes)),
            "rare_tags": sorted(set(rare_tags)),
            "confidence": "medium",
        }
    return out


compute_album_uniqueness = build_album_uniqueness


def records_to_jsonl_rows(
    records: list[PlateRecord],
    *,
    album_meta: dict[str, dict[str, Any]],
    written_by: str,
) -> list[dict[str, Any]]:
    """Serialize scored `PlateRecord` entries into `chromatic.act_depth.v1` JSONL rows."""
    rows: list[dict[str, Any]] = []
    for rec in sorted(records, key=lambda r: (r.act_group, r.shoot_key, r.record_id)):
        raw_path = rec.paths.get("raw", "")
        if raw_path and Path(raw_path).is_file():
            h = hashlib.sha256()
            with Path(raw_path).open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 16), b""):
                    h.update(chunk)
            evidence = f"sha256:{h.hexdigest()}"
        else:
            evidence = rec.record_id

        album = album_meta.get(rec.shoot_key, {})
        for lane in album.get("rare_lanes") or []:
            flag = f"unique_lane:{lane}"
            if flag not in rec.flags:
                rec.flags.append(flag)
        for tag in album.get("rare_tags") or []:
            flag = f"unique_tag:{tag}"
            if flag not in rec.flags and tag in rec.tags:
                rec.flags.append(flag)
        if float(album.get("uniqueness_score", 0.0)) >= 0.55 and "album_unusual" not in rec.flags:
            rec.flags.append("album_unusual")

        rows.append(
            {
                "schema": "chromatic.act_depth.v1",
                "written_by": written_by,
                "source_evidence": evidence,
                "confidence_tier": "verified_cpu",
                "supersedes_id": None,
                "record_id": rec.record_id,
                "shoot_key": rec.shoot_key,
                "album_id": rec.album_id,
                "act_group": rec.act_group,
                "visual_act": rec.visual_act,
                "beat_id": rec.beat_id,
                "surface_stage": rec.surface_stage,
                "tags": rec.tags,
                "lanes": rec.lanes,
                "paths": {
                    "raw_rel": rec.plate_rel,
                    "raw_abs": rec.paths.get("raw", ""),
                    "pose_rel": rec.paths.get("pose", ""),
                    "depth_rel": rec.paths.get("depth", ""),
                    "outline_rel": rec.paths.get("outline", ""),
                },
                "metrics": rec.metrics,
                "flags": sorted(set(rec.flags)),
                "album_uniqueness": album,
                "human_review": {
                    "depth_verdict": None,
                    "outline_verdict": None,
                    "notes": None,
                },
            }
        )
    return rows


def render_act_depth_sheet(
    library_root: Path,
    records: list[PlateRecord],
    *,
    title: str,
    out_path: Path,
    max_rows: int = 8,
    prefer_flags: tuple[str, ...] = ("missing_depth", "depth_outlier_flat", "depth_outlier_busy"),
) -> None:
    """Build a human review contact sheet: Plate | Depth | Outline per row."""
    del title

    def _rank(rec: PlateRecord) -> tuple[int, str]:
        hit = sum(1 for f in prefer_flags if f in rec.flags)
        return (-hit, rec.record_id)

    picked = sorted(records, key=_rank)[:max_rows]
    if not picked:
        return

    base = Path(library_root).resolve()
    tw, th, hh, pad = 240, 240, 34, 8
    cols = ("Plate", "Depth", "Outline")
    sheet_w = len(cols) * tw + (len(cols) + 1) * pad
    sheet_h = len(picked) * (th + hh + pad) + pad
    canvas = Image.new("RGB", (sheet_w, sheet_h), (17, 19, 24))
    draw = ImageDraw.Draw(canvas)

    for r_idx, rec in enumerate(picked):
        oy = pad + r_idx * (th + hh + pad)
        header = (
            f"{rec.shoot_key} · {rec.record_id.split('/')[-1]} | {','.join(rec.flags[:3]) or 'ok'}"
        )
        panels: list[tuple[str, Path | None]] = [
            ("Plate", Path(rec.paths["raw"]) if rec.paths.get("raw") else None),
            ("Depth", base / rec.paths["depth"] if rec.paths.get("depth") else None),
            ("Outline", base / rec.paths["outline"] if rec.paths.get("outline") else None),
        ]
        draw.rectangle([pad, oy, sheet_w - pad, oy + hh - 1], fill=(24, 27, 34))
        draw.text((pad + 8, oy + 8), header[:118], fill=(230, 234, 240))
        for c_idx, (_label, pth) in enumerate(panels):
            ox = pad + c_idx * (tw + pad)
            if pth is not None and pth.is_file():
                with Image.open(pth) as opened:
                    im = opened.convert("RGB")
            else:
                im = Image.new("RGB", (tw, th), (24, 27, 34))
                d2 = ImageDraw.Draw(im)
                d2.text((12, 12), "abstained", fill=(148, 163, 184))
            im.thumbnail((tw, th), Image.Resampling.LANCZOS)
            px = ox + (tw - im.width) // 2
            py = oy + hh + (th - im.height) // 2
            canvas.paste(im, (px, py))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG")


render_contact_sheet = render_act_depth_sheet


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    path.write_text(text, encoding="utf-8")


def _album_summary_rows(
    records: list[PlateRecord],
    album_meta: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    by_shoot: dict[str, list[PlateRecord]] = defaultdict(list)
    for rec in records:
        by_shoot[rec.shoot_key].append(rec)

    rows: list[dict[str, Any]] = []
    for shoot_key, plates in sorted(by_shoot.items()):
        act_counts: dict[str, int] = defaultdict(int)
        missing_depth = 0
        missing_outline = 0
        outliers = 0
        for p in plates:
            act_counts[p.act_group] += 1
            if "missing_depth" in p.flags:
                missing_depth += 1
            if "missing_outline" in p.flags:
                missing_outline += 1
            if any("outlier" in f for f in p.flags):
                outliers += 1
        meta = album_meta.get(shoot_key, {})
        flags: list[str] = []
        if float(meta.get("uniqueness_score", 0)) >= 0.55:
            flags.append("album_unusual")
        if missing_depth > len(plates) // 2:
            flags.append("needs_depth_batch")
        rows.append(
            {
                "schema": "chromatic.act_depth_album.v1",
                "shoot_key": shoot_key,
                "plate_count": len(plates),
                "primary_act_group": (
                    max(act_counts.items(), key=lambda kv: kv[1])[0] if act_counts else "body_only"
                ),
                "act_mix": dict(act_counts),
                "missing_depth_pct": round(100.0 * missing_depth / max(1, len(plates)), 1),
                "missing_outline_pct": round(100.0 * missing_outline / max(1, len(plates)), 1),
                "map_outlier_plates": outliers,
                "lanes": plates[0].lanes if plates else [],
                "tags": plates[0].tags if plates else [],
                "uniqueness": meta,
                "flags": flags,
                "human_review": {"album_notes": None, "depth_pipeline": None},
            }
        )
    rows.sort(key=lambda r: (-float(r["uniqueness"].get("uniqueness_score", 0)), r["shoot_key"]))
    return rows


def build_act_depth_review(
    library_root: Path | None = None,
    out_dir: Path | None = None,
    *,
    shoot_keys: set[str] | None = None,
    max_plates_per_sheet: int = 10,
    written_by: str = "reference_studio.act_depth",
    storyboard_root: Path | None = None,
) -> dict[str, Any]:
    """Build Act-Depth Review JSONL manifests and per-act contact sheets."""
    base = Path(library_root).resolve() if library_root is not None else default_ref_lib_root()
    dest = (
        Path(out_dir).resolve()
        if out_dir is not None
        else (base / "prototypes" / "act_depth_review").resolve()
    )

    t0 = time.perf_counter()
    records = load_shoot_plates(base, shoot_keys=shoot_keys, storyboard_root=storyboard_root)
    for rec in records:
        score_plate_maps(base, rec)

    apply_cohort_outliers(records)
    album_meta = build_album_uniqueness(records)

    plate_rows = records_to_jsonl_rows(records, album_meta=album_meta, written_by=written_by)
    album_rows = _album_summary_rows(records, album_meta)
    _write_jsonl(dest / "act_depth_plates.jsonl", plate_rows)
    _write_jsonl(dest / "act_depth_albums.jsonl", album_rows)

    by_act: dict[str, list[PlateRecord]] = defaultdict(list)
    for rec in records:
        by_act[rec.act_group].append(rec)
    for act in CANONICAL_ACTS:
        act_rows = [r for r in plate_rows if r["act_group"] == act]
        if act_rows:
            _write_jsonl(dest / "by_act" / f"{act}.jsonl", act_rows)
        if act in by_act:
            render_act_depth_sheet(
                base,
                by_act[act],
                title=act,
                out_path=dest / "sheets" / f"{act}_act_depth.png",
                max_rows=max_plates_per_sheet,
            )

    unusual = [r for r in album_rows if "album_unusual" in r["flags"]]
    needs_depth = [r for r in album_rows if "needs_depth_batch" in r["flags"]]
    _write_jsonl(dest / "albums_needs_depth.jsonl", needs_depth)
    _write_jsonl(dest / "albums_unusual.jsonl", unusual)

    summary = {
        "written_by": written_by,
        "source_evidence": str(base / "reference_library.db"),
        "confidence_tier": "verified_cpu",
        "supersedes_id": None,
        "plate_rows": len(plate_rows),
        "shoot_count": len({r.shoot_key for r in records}),
        "missing_depth": sum(1 for r in records if "missing_depth" in r.flags),
        "missing_outline": sum(1 for r in records if "missing_outline" in r.flags),
        "unusual_albums": len(unusual),
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "out_dir": str(dest),
    }
    (dest / "act_depth_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


# ---------------------------------------------------------------------------
# Chromatic_Router fail-closed GPU mutex & ComfyUI-Art sidecar extraction
# ---------------------------------------------------------------------------


def check_router_status(
    status_url: str | None = None,
    *,
    timeout_s: float = DEFAULT_ROUTER_TIMEOUT_S,
    allow_unreachable: bool = False,
) -> dict[str, Any]:
    """Query `Chromatic_Router` (`http://127.0.0.1:8795/status`) fail-closed."""
    url = (
        status_url
        or os.environ.get("CHROMATIC_ROUTER_URL", "").strip()
        or DEFAULT_ROUTER_STATUS_URL
    ).strip()
    req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=float(timeout_s)) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise GpuTurnBlockedError(
                f"Chromatic_Router returned invalid payload type {type(payload).__name__}"
            )
    except (OSError, TimeoutError, ValueError, urllib.error.URLError, json.JSONDecodeError) as exc:
        if allow_unreachable:
            return {
                "holder": "unknown",
                "allowed": True,
                "reachable": False,
                "mode": "offline_override",
                "reason": f"Router unreachable ({exc}); offline override enabled.",
            }
        raise GpuTurnBlockedError(
            f"GPU turn blocked (fail-closed): Chromatic_Router unreachable at {url} ({exc})."
        ) from exc

    holder = str(payload.get("holder") or "unknown").strip().lower() or "unknown"
    explicit_allowed = payload.get("allowed")
    blocked = holder in BLOCKED_HOLDERS or explicit_allowed is False
    if blocked:
        raise GpuTurnBlockedError(
            f"GPU turn blocked: Chromatic_Router holder={holder!r} owns the card.",
            status=payload,
        )
    return {
        "holder": holder,
        "allowed": True,
        "reachable": True,
        "mode": "router_http",
        "hold": payload.get("hold"),
        "raw": payload,
    }


def _coerce_pil_image(image: Image.Image | str | Path | Any) -> Image.Image:
    if isinstance(image, Image.Image):
        return image.copy()
    if isinstance(image, (str, Path)):
        with Image.open(image) as opened:
            return opened.convert("RGB")
    if hasattr(image, "detach") and hasattr(image, "cpu") and hasattr(image, "numpy"):
        arr = image.detach().cpu().numpy()
        if arr.ndim == 4:
            arr = arr[0]
        image = arr
    if np is not None and isinstance(image, np.ndarray):
        arr = image
        if arr.dtype != np.uint8:
            max_val = float(arr.max()) if arr.size else 0.0
            scale = 255.0 if max_val <= 1.0 else 1.0
            arr = np.clip(arr * scale, 0.0, 255.0).astype(np.uint8)
        return Image.fromarray(arr)
    raise TypeError(f"Unsupported image input type: {type(image).__name__}")


def _save_pil_png_atomic(img: Image.Image, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".tmp_sidecar_", suffix=".png")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            img.save(handle, format="PNG")
        os.replace(tmp_path, dest)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _generate_cpu_depth_fallback(image: Image.Image, *, size: tuple[int, int]) -> Image.Image:
    gray = ImageOps.grayscale(image)
    if gray.size != size:
        gray = gray.resize(size, Image.Resampling.LANCZOS)
    return gray.filter(ImageFilter.GaussianBlur(radius=2.0))


def _to_comfy_image_tensor(image: Image.Image) -> Any:
    numpy = _require_numpy()
    torch_mod = importlib.import_module("torch")
    arr = numpy.asarray(image.convert("RGB"), dtype=numpy.float32) / 255.0
    return torch_mod.from_numpy(arr).unsqueeze(0)


def _pick_da3_model_name(candidates: Any) -> str | None:
    if not candidates:
        return None
    da3_names = [str(name) for name in candidates if "depth_anything_3" in str(name).lower()]
    if not da3_names:
        return None
    for preferred in ("mono_large", "large", "base", "small"):
        for name in da3_names:
            if preferred in name.lower():
                return name
    return da3_names[0]


def _import_aux_module() -> Any | None:
    for mod_name in ("comfyui_controlnet_aux", "custom_nodes.comfyui_controlnet_aux"):
        try:
            return importlib.import_module(mod_name)
        except ImportError:
            continue
    return None


class SidecarExtractorSession:
    """Reusable sidecar extractor supporting DA3/DWpose in ComfyUI-Art or custom callables."""

    def __init__(
        self,
        *,
        preprocessor_fn: Callable[[Image.Image], Any] | None = None,
        status_url: str | None = None,
        allow_offline_router: bool = False,
        enable_native: bool = False,
    ) -> None:
        self.preprocessor_fn = preprocessor_fn
        self.status_url = status_url
        self.allow_offline_router = allow_offline_router
        self._gpu_checked = False
        self.enable_native = enable_native
        self._da3_initialized = False
        self._da3_model: Any | None = None
        self._da3_nodes: Any | None = None
        self._da3_preprocess: Any | None = None
        self._torch: Any | None = None
        self._aux_initialized = False
        self._dw_cls: Any | None = None
        self._dw_instance: Any | None = None
        self._depth_cls: Any | None = None
        self._depth_instance: Any | None = None

    def _ensure_gpu_turn(self) -> None:
        if self._gpu_checked:
            return
        status = check_router_status(
            self.status_url,
            allow_unreachable=self.allow_offline_router,
        )
        self.enable_native = self.enable_native and status.get("reachable", False)
        self._gpu_checked = True

    def _ensure_da3(self) -> None:
        if self._da3_initialized:
            return
        self._da3_initialized = True
        try:
            folder_paths = importlib.import_module("folder_paths")
            da3_preprocess = importlib.import_module("comfy.ldm.depth_anything_3.preprocess")
            nodes_da3 = importlib.import_module("comfy_extras.nodes_depth_anything_3")
            torch_mod = importlib.import_module("torch")
        except ImportError:
            return

        try:
            model_name = _pick_da3_model_name(folder_paths.get_filename_list("geometry_estimation"))
            if model_name is None:
                return
            loaded = nodes_da3.LoadDA3Model.execute(model_name, "default")
            unwrapped = getattr(loaded, "result", loaded)
            model = unwrapped[0] if isinstance(unwrapped, (tuple, list)) else unwrapped
            self._da3_model = model
            self._da3_nodes = nodes_da3
            self._da3_preprocess = da3_preprocess
            self._torch = torch_mod
        except Exception:
            self._da3_model = None

    def _run_da3(self, image: Image.Image) -> Image.Image | None:
        self._ensure_da3()
        if self._da3_model is None or self._da3_nodes is None or self._da3_preprocess is None:
            return None
        try:
            img_tensor = _to_comfy_image_tensor(image)
            depth, _confidence, sky = self._da3_nodes._run_da3(
                self._da3_model, img_tensor, process_res=504
            )
            sky_0 = sky[0] if sky is not None else None
            norm = self._da3_preprocess.normalize_depth_v2_style(depth[0], sky_0)
            if self._torch is None or not isinstance(norm, self._torch.Tensor):
                return None
            arr = (norm.detach().float().clamp(0.0, 1.0).cpu().numpy() * 255.0).astype(np.uint8)
            return Image.fromarray(arr, mode="L")
        except Exception:
            return None

    def _ensure_aux(self) -> None:
        if self._aux_initialized:
            return
        self._aux_initialized = True
        aux_mod = _import_aux_module()
        if aux_mod is None:
            return
        mappings = getattr(aux_mod, "NODE_CLASS_MAPPINGS", None)
        if not isinstance(mappings, dict):
            mappings = {}
        self._dw_cls = getattr(aux_mod, "DWPreprocessor", None) or mappings.get("DWPreprocessor")
        self._depth_cls = (
            getattr(aux_mod, "DepthAnythingV2", None)
            or getattr(aux_mod, "DepthAnythingV2Preprocessor", None)
            or mappings.get("DepthAnythingV2Preprocessor")
        )

    def _run_cached_aux(
        self, cls_obj: Any, cached_instance: Any | None, image: Image.Image
    ) -> tuple[Image.Image | None, Any | None]:
        if cls_obj is None:
            return None, cached_instance
        try:
            instance = cached_instance
            if instance is None:
                instance = cls_obj() if callable(cls_obj) else cls_obj
            fn_name = getattr(cls_obj, "FUNCTION", None) or getattr(instance, "FUNCTION", None)
            is_comfy_node = hasattr(cls_obj, "INPUT_TYPES") or hasattr(instance, "INPUT_TYPES")
            arg: Any = _to_comfy_image_tensor(image) if is_comfy_node else image

            if isinstance(fn_name, str) and hasattr(instance, fn_name):
                method = getattr(instance, fn_name)
                out = method(image=arg) if is_comfy_node else method(arg)
            elif hasattr(instance, "execute") and callable(instance.execute):
                out = instance.execute(arg)
            elif callable(instance):
                out = instance(arg)
            else:
                return None, instance

            if isinstance(out, dict) and "result" in out:
                out = out["result"]
            if isinstance(out, tuple) and out:
                out = out[0]
            if out is None:
                return None, instance
            return _coerce_pil_image(out), instance
        except Exception:
            return None, cached_instance

    def extract(
        self,
        src_path: str | Path,
        pose_path: str | Path,
        depth_path: str | Path,
    ) -> dict[str, str]:
        """Extract pose and depth PNG sidecars using cached model instances."""
        src = Path(src_path)
        pose_dest = Path(pose_path)
        depth_dest = Path(depth_path)

        with Image.open(src) as opened:
            src_img = opened.convert("RGB")

        if self.preprocessor_fn is not None:
            result = self.preprocessor_fn(src_img)
            if isinstance(result, dict):
                pose_raw = result.get("pose")
                depth_raw = result.get("depth")
                extractor_name = str(result.get("extractor") or "custom_preprocessor")
            elif isinstance(result, tuple) and len(result) == 2:
                pose_raw, depth_raw = result
                extractor_name = "custom_preprocessor"
            else:
                raise ValueError(
                    "preprocessor_fn must return (pose_image, depth_image) or "
                    "{'pose': ..., 'depth': ...}"
                )
            _save_pil_png_atomic(_coerce_pil_image(pose_raw), pose_dest)
            _save_pil_png_atomic(_coerce_pil_image(depth_raw), depth_dest)
            return {
                "extractor": extractor_name,
                "pose_path": str(pose_dest),
                "depth_path": str(depth_dest),
            }

        self._ensure_gpu_turn()

        da3_depth = aux_pose = aux_depth = None
        if self.enable_native:
            da3_depth = self._run_da3(src_img)
            self._ensure_aux()
            aux_pose, self._dw_instance = self._run_cached_aux(
                self._dw_cls, self._dw_instance, src_img
            )
            if da3_depth is None:
                aux_depth, self._depth_instance = self._run_cached_aux(
                    self._depth_cls, self._depth_instance, src_img
                )

        pose_img = aux_pose if aux_pose is not None else generate_outline_image(src_img, size=512)
        if da3_depth is not None:
            depth_img = da3_depth
        elif aux_depth is not None:
            depth_img = aux_depth
        else:
            depth_img = _generate_cpu_depth_fallback(src_img, size=pose_img.size)

        if aux_pose is not None and da3_depth is not None:
            extractor = "comfyui_controlnet_aux+native_da3"
        elif da3_depth is not None:
            extractor = "native_da3"
        elif aux_pose is not None or aux_depth is not None:
            extractor = "comfyui_controlnet_aux"
        else:
            extractor = "dog_fallback"

        _save_pil_png_atomic(pose_img, pose_dest)
        _save_pil_png_atomic(depth_img, depth_dest)
        return {
            "extractor": extractor,
            "pose_path": str(pose_dest),
            "depth_path": str(depth_dest),
        }


def build_sidecars_batch(
    root: Path,
    plates: Sequence[Path],
    *,
    limit: int = 0,
    session: SidecarExtractorSession | None = None,
    preprocessor_fn: Callable[[Image.Image], Any] | None = None,
    status_url: str | None = None,
    allow_offline_router: bool = False,
    on_progress: Callable[[int, str, str], None] | None = None,
) -> dict[str, Any]:
    """Generate missing pose and depth sidecars for a sequence of plates under `root`."""
    base = Path(root).resolve()
    active_session = session or SidecarExtractorSession(
        preprocessor_fn=preprocessor_fn,
        status_url=status_url,
        allow_offline_router=allow_offline_router,
    )

    made = 0
    skipped = 0
    failed = 0
    extractor = ""
    errors: list[dict[str, str]] = []
    items: list[dict[str, str]] = []

    for plate in plates:
        rel_posix = plate.resolve().relative_to(base).as_posix()
        pose_rel, depth_rel = map_relative_paths(rel_posix)
        pose_dest = safe_output_path(base, pose_rel)
        depth_dest = safe_output_path(base, depth_rel)
        if pose_dest.is_file() and depth_dest.is_file():
            skipped += 1
            continue
        if limit and made >= limit:
            break
        try:
            result = active_session.extract(plate, pose_dest, depth_dest)
        except GpuTurnBlockedError:
            raise
        except Exception as exc:
            failed += 1
            errors.append({"plate": rel_posix, "error": str(exc)})
            if on_progress is not None:
                on_progress(made, f"fail:{exc}", rel_posix)
            continue
        extractor = str(result.get("extractor") or extractor)
        made += 1
        items.append({"plate": rel_posix, "pose_file": pose_rel, "depth_file": depth_rel})
        if on_progress is not None:
            on_progress(made, extractor, rel_posix)

    return {
        "made": made,
        "skipped": skipped,
        "failed": failed,
        "errors": errors,
        "extractor": extractor,
        "items": items,
    }


def missing_plates_for_fill(library_root: Path, *, limit: int = 0) -> list[Path]:
    """Collect existing raw plate paths flagged `missing_depth` in `act_depth_plates.jsonl`."""
    base = Path(library_root).resolve()
    review_dir = base / "prototypes" / "act_depth_review"
    albums_path = review_dir / "albums_needs_depth.jsonl"
    keys: set[str] = set()
    if albums_path.is_file():
        for line in albums_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict) and row.get("shoot_key"):
                keys.add(str(row["shoot_key"]))

    plates_path = review_dir / "act_depth_plates.jsonl"
    if not plates_path.is_file():
        return []

    found: list[Path] = []
    for line in plates_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        if keys and row.get("shoot_key") not in keys:
            continue
        if "missing_depth" not in (row.get("flags") or []):
            continue
        rel = str((row.get("paths") or {}).get("raw_rel") or "").strip()
        if not rel:
            continue
        try:
            target, _ = validate_relative_path(rel, base)
        except (PathTraversalError, ValueError):
            continue
        if target.is_file():
            found.append(target)
        if limit and len(found) >= limit:
            break
    return found


def _maybe_reexec_comfy_venv(argv: list[str] | None, *, allow_offline_router: bool) -> int | None:
    """Delegate to ComfyUI-Art venv when available and needed for DA3 GPU extraction."""
    if allow_offline_router or os.environ.get("CHROMATIC_DEPTH_VENV") == "1":
        return None
    comfy_root = _default_comfy_art_root()
    venv_root = comfy_root / ".venv"
    venv_py = venv_root / "Scripts" / "python.exe"
    if not venv_py.is_file():
        return None
    if Path(sys.prefix).resolve() == venv_root.resolve():
        if str(comfy_root) not in sys.path:
            sys.path.insert(0, str(comfy_root))
        return None
    # Only re-exec when invoked directly via CLI with an active ComfyUI-Art venv present
    env = os.environ.copy()
    env["CHROMATIC_DEPTH_VENV"] = "1"
    src_root = str(Path(__file__).resolve().parents[1])
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_root}{os.pathsep}{existing_pp}" if existing_pp else src_root
    cmd = [str(venv_py), "-m", "reference_studio", "act-depth", *(argv or [])]
    return subprocess.call(cmd, env=env)


def fill_act_depth_sidecars(
    library_root: Path | None = None,
    *,
    limit: int = 0,
    status_url: str | None = None,
    allow_offline_router: bool = False,
    enable_native: bool = False,
    preprocessor_fn: Callable[[Image.Image], Any] | None = None,
    on_progress: Callable[[int, str, str], None] | None = None,
) -> dict[str, Any]:
    """Fill sidecars on CPU unless native extraction is explicitly requested."""
    base = Path(library_root).resolve() if library_root is not None else default_ref_lib_root()
    comfy_root = _default_comfy_art_root()
    if enable_native and comfy_root.is_dir() and str(comfy_root) not in sys.path:
        sys.path.insert(0, str(comfy_root))

    router_status = (
        {"holder": "custom_preprocessor", "allowed": True, "mode": "custom"}
        if preprocessor_fn is not None
        else check_router_status(status_url, allow_unreachable=allow_offline_router)
    )
    plates = missing_plates_for_fill(base, limit=limit)
    report = build_sidecars_batch(
        base,
        plates,
        limit=limit,
        session=SidecarExtractorSession(
            preprocessor_fn=preprocessor_fn,
            status_url=status_url,
            allow_offline_router=allow_offline_router,
            enable_native=enable_native and router_status.get("reachable", False),
        ),
        on_progress=on_progress,
    )
    report["queued_plates"] = len(plates)
    report["router_status"] = router_status
    out_path = safe_output_path(base, "prototypes/act_depth_review/depth_fill_report.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


# ---------------------------------------------------------------------------
# Mounted :8199 Act-Depth Review aiohttp routes
# ---------------------------------------------------------------------------


def latest_corrections(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Return the latest correction row per `record_id` from JSONL rows."""
    latest: dict[str, dict[str, Any]] = {}
    for row in rows:
        rid = str(row.get("record_id") or "")
        if rid:
            latest[rid] = row
    return latest


def resolve_media(library_root: Path, rel: str) -> Path:
    """Resolve and validate a relative media path inside `library_root`."""
    resolved, _rel = validate_relative_path(rel, library_root)
    if not resolved.is_file():
        raise FileNotFoundError(rel)
    return resolved


def mount_act_depth_routes(
    app: web.Application,
    library: ReferenceLibrary | None = None,
) -> None:
    """Mount `/act-depth` UI and Act-Depth Review JSON/image endpoints onto `app`."""
    lib = library if library is not None else ReferenceLibrary()

    def _add_route(method: str, path: str, handler: Any) -> None:
        if not already_registered(app.router.routes(), method, path):
            getattr(app.router, f"add_{method.lower()}")(path, handler)

    async def act_depth_page(request: web.Request) -> web.Response:
        """Depth Tagger is the single HITL home; keep Act-Depth APIs, redirect the UI."""
        from urllib.parse import urlencode

        params = {str(k): str(v) for k, v in request.query.items()}
        act = str(params.get("act") or "").strip()
        if act and not str(params.get("act_group") or "").strip():
            params["act_group"] = act
        params["from"] = "act-depth"
        raise web.HTTPFound(location="/?" + urlencode(params))

    async def get_albums(request: web.Request) -> web.Response:
        del request
        albums = await asyncio.to_thread(lib.load_review_albums)
        return web.json_response({"albums": albums}, status=200)

    async def get_review_plates(request: web.Request) -> web.Response:
        act = str(request.query.get("act") or "").strip()
        shoot = str(request.query.get("shoot") or "").strip()
        flag = str(request.query.get("flag") or "").strip()
        try:
            offset = max(0, int(request.query.get("offset") or 0))
            limit = max(1, min(500, int(request.query.get("limit") or 24)))
        except ValueError:
            return web.json_response({"error": "Invalid limit/offset"}, status=400)
        rows = await asyncio.to_thread(lib.load_review_plates, act=act, shoot=shoot, flag=flag)
        return web.json_response(
            {"total": len(rows), "offset": offset, "plates": rows[offset : offset + limit]},
            status=200,
        )

    async def get_image(request: web.Request) -> web.Response:
        rel = str(
            request.query.get("rel") or request.query.get("file") or request.query.get("path") or ""
        ).strip()
        if not rel:
            return web.json_response({"error": "Missing 'rel' query parameter"}, status=400)
        try:
            target = lib.resolve_media_path(rel)
        except (PathTraversalError, FileNotFoundError, ValueError) as exc:
            if isinstance(exc, FileNotFoundError):
                return web.json_response({"error": "not found"}, status=404)
            return error_response_for(exc)
        if target.suffix.lower() not in ALLOWED_IMAGE_EXTENSIONS:
            return web.json_response({"error": "Unsupported image extension"}, status=403)
        return web.FileResponse(target)

    async def post_correction(request: web.Request) -> web.Response:
        if not is_loopback_remote(getattr(request, "remote", None)):
            return web.json_response({"error": "Loopback clients only"}, status=403)
        body, err = await parse_json_object(request, allow_empty=False)
        if err is not None:
            return err
        assert body is not None
        try:
            saved = await asyncio.to_thread(lib.save_review_correction, body)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response({"saved": saved}, status=200)

    async def post_corrections(request: web.Request) -> web.Response:
        if not is_loopback_remote(getattr(request, "remote", None)):
            return web.json_response({"error": "Loopback clients only"}, status=403)
        body, err = await parse_json_object(request, allow_empty=False)
        if err is not None:
            return err
        assert body is not None
        items = body.get("corrections")
        if not isinstance(items, list):
            return web.json_response({"error": "corrections list is required"}, status=400)
        try:
            saved = await asyncio.to_thread(lib.save_review_corrections, items)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response({"saved": saved, "count": len(saved)}, status=200)

    async def export_act_depth(request: web.Request) -> web.Response:
        fmt = str(request.query.get("format") or "json").strip().lower()
        records = await asyncio.to_thread(lib.export_reviews_jsonl)
        if fmt == "jsonl":
            body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records)
            return web.Response(text=body, content_type="application/x-ndjson", status=200)
        return web.json_response({"count": len(records), "records": records}, status=200)

    _add_route("GET", "/act-depth", act_depth_page)
    _add_route("GET", "/review", act_depth_page)
    _add_route("GET", "/api/act-depth/albums", get_albums)
    _add_route("GET", "/api/act-depth/plates", get_review_plates)
    _add_route("GET", "/api/act-depth/image", get_image)
    _add_route("POST", "/api/act-depth/correction", post_correction)
    _add_route("POST", "/api/act-depth/corrections", post_corrections)
    _add_route("GET", "/api/act-depth/export", export_act_depth)

    # Non-conflicting compatibility aliases shared with server.py
    _add_route("GET", "/api/albums", get_albums)
    _add_route("GET", "/api/review/plates", get_review_plates)
    _add_route("GET", "/media", get_image)
    _add_route("POST", "/api/correction", post_correction)
    _add_route("POST", "/api/corrections", post_corrections)


# ---------------------------------------------------------------------------
# CLI entrypoint (`ref-studio act-depth`)
# ---------------------------------------------------------------------------


def cli_main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `ref-studio act-depth {build,fill-sidecars}`."""
    parser = argparse.ArgumentParser(
        prog="ref-studio act-depth",
        description="Build Act-Depth Review manifests/sheets or fill missing pose/depth sidecars.",
    )
    sub = parser.add_subparsers(dest="subcommand")

    build_p = sub.add_parser(
        "build",
        help="Build Act-Depth JSONL manifests and per-act contact sheets.",
    )
    build_p.add_argument(
        "--root",
        "--library-root",
        dest="root",
        type=Path,
        default=default_ref_lib_root(),
        help="Reference library root (defaults to REFERENCE_LIBRARY_ROOT).",
    )
    build_p.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Output directory (defaults to <root>/prototypes/act_depth_review).",
    )
    build_p.add_argument(
        "--shoot",
        action="append",
        default=[],
        help="Limit build to one or more shoot_key values.",
    )
    build_p.add_argument(
        "--max-plates-per-sheet",
        type=int,
        default=10,
        help="Maximum plates rendered per act contact sheet (default: 10).",
    )
    build_p.add_argument(
        "--written-by",
        default="ref-studio act-depth",
        help="Provenance written_by identifier.",
    )

    fill_p = sub.add_parser(
        "fill-sidecars",
        help="Fill missing pose/depth sidecars gated by Chromatic_Router.",
    )
    fill_p.add_argument(
        "--root",
        "--library-root",
        dest="root",
        type=Path,
        default=default_ref_lib_root(),
        help="Reference library root (defaults to REFERENCE_LIBRARY_ROOT).",
    )
    fill_p.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Maximum number of missing plates to extract (0 = all).",
    )
    fill_p.add_argument(
        "--router-url",
        default=DEFAULT_ROUTER_STATUS_URL,
        help=f"Chromatic_Router status endpoint (default: {DEFAULT_ROUTER_STATUS_URL}).",
    )
    fill_p.add_argument(
        "--allow-offline-router",
        action="store_true",
        help=(
            "Allow CPU fallback if Chromatic_Router is unreachable "
            "(still blocks lmstudio/ollama/mixed)."
        ),
    )
    fill_p.add_argument(
        "--use-comfy-venv",
        action="store_true",
        help="Re-exec inside ComfyUI-Art .venv when available for native DA3 extraction.",
    )

    args = parser.parse_args(argv)
    if not args.subcommand:
        parser.print_help()
        return 0

    if args.subcommand == "build":
        shoot_keys = set(args.shoot) if args.shoot else None
        summary = build_act_depth_review(
            args.root,
            args.out_dir,
            shoot_keys=shoot_keys,
            max_plates_per_sheet=args.max_plates_per_sheet,
            written_by=args.written_by,
        )
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    if args.subcommand == "fill-sidecars":
        if args.use_comfy_venv:
            rc = _maybe_reexec_comfy_venv(
                argv, allow_offline_router=bool(args.allow_offline_router)
            )
            if rc is not None:
                return rc
        try:
            report = fill_act_depth_sidecars(
                args.root,
                limit=args.limit,
                status_url=args.router_url,
                enable_native=args.use_comfy_venv,
                allow_offline_router=bool(args.allow_offline_router),
            )
        except GpuTurnBlockedError as exc:
            print(json.dumps({"error": str(exc), "status": exc.status}), file=sys.stderr)
            return 1
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 1 if report["failed"] else 0

    parser.print_help()
    return 2
