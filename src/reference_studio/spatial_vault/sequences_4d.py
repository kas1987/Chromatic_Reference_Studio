"""Pass 3: 4D motion sequence & keyframe validation and ingestion into spatial_vault.db."""

from __future__ import annotations

import json
import math
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from reference_studio.path_guard import safe_child, safe_output_path
from reference_studio.spatial_vault.clay_validator import validate_clay_glb
from reference_studio.spatial_vault.importer import _copy_if_needed, map_interaction_bucket
from reference_studio.spatial_vault.schema import (
    DEFAULT_VAULT_SUBDIR,
    QUADRANT_FITS,
    SpatialVaultDB,
    normalize_rel_path,
    sha256_file,
)

VALID_MOTION_PHASES: tuple[str, ...] = ("onset", "mid_transition", "peak_hold", "settle")
DEFAULT_MAX_KEYFRAMES = 3


@dataclass(frozen=True)
class TrajectoryValidationResult:
    """CPU validation result for a smpl_trajectory.npz archive."""

    ok: bool
    array_keys: tuple[str, ...]
    inferred_frames: int | None
    reasons: tuple[str, ...]


def validate_trajectory_npz(
    npz_path: str | Path, *, expected_frames: int | None = None
) -> TrajectoryValidationResult:
    """Validate that smpl_trajectory.npz is a readable NPZ archive with consistent frames."""
    import numpy as np

    path = Path(npz_path)
    if not path.is_file():
        return TrajectoryValidationResult(
            ok=False, array_keys=(), inferred_frames=None, reasons=(f"missing file: {path}",)
        )
    try:
        if not zipfile.is_zipfile(path):
            raise ValueError("expected a zipped NPZ archive")
        with np.load(path, allow_pickle=False) as archive:
            keys = tuple(archive.files)
            if not keys:
                return TrajectoryValidationResult(
                    ok=False,
                    array_keys=(),
                    inferred_frames=None,
                    reasons=("empty .npz archive (no arrays)",),
                )
            first_dims = []
            for key in keys:
                data = archive[key]
                if not isinstance(data, np.ndarray) or not np.issubdtype(data.dtype, np.number):
                    raise ValueError(f"{key} must be numeric")
                if not np.isfinite(data).all():
                    raise ValueError(f"{key} contains non-finite values")
                if data.ndim and key not in {"betas", "shape", "fps"}:
                    first_dims.append(data.shape[0])
    except (OSError, ValueError, EOFError, TypeError, zipfile.BadZipFile) as exc:
        return TrajectoryValidationResult(
            ok=False,
            array_keys=(),
            inferred_frames=None,
            reasons=(f"corrupt or unreadable .npz: {exc}",),
        )

    if not first_dims:
        return TrajectoryValidationResult(
            ok=False,
            array_keys=keys,
            inferred_frames=None,
            reasons=("no non-empty trajectory arrays in .npz",),
        )

    inferred = max(first_dims)
    reasons: list[str] = []
    if len(set(first_dims)) != 1 or inferred <= 0:
        reasons.append("inconsistent or empty frame arrays")
    if expected_frames is not None:
        if expected_frames < 1:
            reasons.append(f"invalid expected_frames={expected_frames}")
        elif expected_frames not in first_dims:
            reasons.append(
                f"frame count mismatch: manifest total_frames={expected_frames}, "
                f"npz leading dims={sorted(set(first_dims))}"
            )
    return TrajectoryValidationResult(
        ok=len(reasons) == 0,
        array_keys=keys,
        inferred_frames=inferred,
        reasons=tuple(reasons),
    )


def _integer(value: Any, field: str) -> int:
    if isinstance(value, bool) or not str(value).isdecimal():
        raise ValueError(f"Invalid {field}")
    return int(value)


def ingest_4d_clip_dir(
    clip_dir: str | Path,
    *,
    ref_media_root: str | Path,
    vault_root: str | Path | None = None,
    max_keyframes: int = DEFAULT_MAX_KEYFRAMES,
    dry_run: bool = False,
    written_by: str = "ingest_4d_sequence",
) -> dict[str, Any]:
    """Validate and register a 4D clip directory (manifest + trajectory + keyframe GLBs).

    Expected layout inside `clip_dir`:
      - motion_manifest.json
      - smpl_trajectory.npz
      - keyframes_glb/<file>.glb (referenced by manifest keyframes)
    """
    src_dir = Path(clip_dir).resolve()
    media_root = Path(ref_media_root).resolve()
    target_vault = (
        Path(vault_root).resolve()
        if vault_root is not None
        else safe_output_path(media_root, DEFAULT_VAULT_SUBDIR)
    )

    manifest_path = safe_output_path(src_dir, "motion_manifest.json")
    traj_path = safe_output_path(src_dir, "smpl_trajectory.npz")
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing motion_manifest.json in {src_dir}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("motion_manifest.json must be a JSON object")

    seq_id = manifest.get("seq_id", src_dir.name)
    if not isinstance(seq_id, str) or not seq_id.strip():
        raise ValueError("Invalid seq_id")
    safe_child(target_vault, seq_id)
    if max_keyframes < 0:
        raise ValueError("Negative keyframe cap")
    fps = float(manifest.get("fps", 0.0))
    total_frames = _integer(manifest.get("total_frames"), "total_frames")
    extractor_model = str(manifest.get("extractor_model") or "4d_humans_track").strip()
    source_video_rel = str(manifest.get("source_video_rel_path") or "").strip()
    motion_tags = manifest.get("motion_tags", [])
    keyframes = manifest.get("keyframes", [])

    if not isinstance(motion_tags, (list, dict)):
        raise ValueError("Invalid motion_tags")
    json.dumps(motion_tags, allow_nan=False)
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError(f"motion_manifest.json fps must be > 0 (got {fps})")
    if total_frames < 1:
        raise ValueError(f"motion_manifest.json total_frames must be >= 1 (got {total_frames})")
    if not source_video_rel:
        raise ValueError("motion_manifest.json requires non-empty source_video_rel_path")
    if not isinstance(keyframes, list):
        raise ValueError("motion_manifest.json keyframes must be a list")

    traj_check = validate_trajectory_npz(traj_path, expected_frames=total_frames)
    if not traj_check.ok:
        raise ValueError(f"Invalid smpl_trajectory.npz: {'; '.join(traj_check.reasons)}")

    selected_kfs = keyframes[: max(0, int(max_keyframes))]
    skipped_over_cap = max(0, len(keyframes) - len(selected_kfs))

    db = SpatialVaultDB(target_vault)
    source_video_rel = db.relative(source_video_rel)
    prefix = f"02_sequences_4d/{seq_id}"
    dst_traj = safe_output_path(target_vault, f"{prefix}/smpl_trajectory.npz")
    dst_manifest = safe_output_path(target_vault, f"{prefix}/motion_manifest.json")
    copies = [(traj_path, dst_traj), (manifest_path, dst_manifest)]
    registered_kfs: list[dict[str, Any]] = []
    rejected_kfs: list[dict[str, Any]] = []
    rigs = []
    seen_frames: set[int] = set()

    for kf in selected_kfs:
        if not isinstance(kf, dict):
            raise ValueError("Invalid keyframe")
        frame_idx = _integer(kf.get("frame_idx"), "frame_idx")
        if frame_idx in seen_frames:
            raise ValueError(f"Duplicate frame_idx={frame_idx}")
        seen_frames.add(frame_idx)
        if not (0 <= frame_idx < total_frames):
            raise ValueError(f"Keyframe frame_idx={frame_idx} out of range [0, {total_frames - 1}]")
        phase = str(kf.get("motion_phase") or "").strip()
        if phase not in VALID_MOTION_PHASES:
            raise ValueError(
                f"Invalid motion_phase={phase!r}; expected one of {VALID_MOTION_PHASES}"
            )
        timestamp_sec = float(kf.get("timestamp_sec", round(frame_idx / fps, 4)))
        glb_rel_in_clip = str(kf.get("glb_file") or "").strip()
        if not math.isfinite(timestamp_sec) or timestamp_sec < 0:
            raise ValueError("Invalid timestamp_sec")
        src_glb = safe_output_path(src_dir, glb_rel_in_clip)
        if src_glb.suffix.lower() != ".glb":
            raise ValueError("Expected a keyframe .glb")
        if not src_glb.is_file():
            raise FileNotFoundError(f"Keyframe GLB not found: {src_glb}")

        clay = validate_clay_glb(src_glb)
        if not clay.is_verified:
            rejected_kfs.append(
                {
                    "frame_idx": frame_idx,
                    "glb_file": glb_rel_in_clip,
                    "reasons": list(clay.reasons),
                }
            )
            continue

        bucket = map_interaction_bucket(kf.get("interaction_bucket") or "solo")
        pose_tag = str(kf.get("pose_tag") or "stand").strip().lower()
        quad_fit = str(kf.get("quadrant_fit") or "unassigned").strip()
        rig_id = f"rig_4d_{seq_id}_f{frame_idx:04d}"

        subjects = _integer(kf.get("subject_count", 1), "subject_count")
        if quad_fit not in QUADRANT_FITS or subjects < 1:
            raise ValueError("Invalid quadrant_fit or subject_count")
        dst = safe_output_path(target_vault, f"{prefix}/keyframes_glb/t_{frame_idx:04d}.glb")
        copies.append((src_glb, dst))
        rigs.append(
            dict(
                rig_id=rig_id,
                mesh_sha256=sha256_file(src_glb),
                glb_rel_path=normalize_rel_path(target_vault, dst),
                source_type="4d_keyframe",
                quadrant_fit=quad_fit,
                interaction_bucket=bucket,
                pose_tag=pose_tag,
                subject_count=subjects,
                height_m=clay.height_m,
                is_verified=True,
                written_by=written_by,
                source_evidence=f"4d_sequence:{seq_id}:frame_{frame_idx}",
                confidence_tier=clay.confidence_tier,
            )
        )

        registered_kfs.append(
            {
                "frame_idx": frame_idx,
                "timestamp_sec": timestamp_sec,
                "motion_phase": phase,
                "rig_id": rig_id,
                "height_m": clay.height_m,
            }
        )

    # Validate every destination and all selected frames before the first write.
    files_copied = sum(_copy_if_needed(a, b, dry_run=True) for a, b in copies)
    if not dry_run:
        db.initialize()
        with db.transaction() as tx:
            tx.register_sequence_4d(
                seq_id=seq_id,
                source_video_rel_path=source_video_rel,
                extractor_model=extractor_model,
                fps=fps,
                total_frames=total_frames,
                trajectory_npz_rel_path=normalize_rel_path(target_vault, dst_traj),
                motion_tags=motion_tags,
                written_by=written_by,
            )
            for frame, rig in zip(registered_kfs, rigs, strict=True):
                existing = tx.rig_for_mesh(rig["mesh_sha256"])
                if existing is None:
                    tx.register_rig(**rig)
                else:
                    frame["rig_id"] = existing
                tx.register_keyframe_4d(
                    seq_id=seq_id,
                    frame_idx=frame["frame_idx"],
                    timestamp_sec=frame["timestamp_sec"],
                    motion_phase=frame["motion_phase"],
                    rig_id=frame["rig_id"],
                )
            for source, destination in copies:
                _copy_if_needed(source, destination, dry_run=False)

    return {
        "seq_id": seq_id,
        "dry_run": dry_run,
        "total_frames": total_frames,
        "fps": fps,
        "trajectory_keys": list(traj_check.array_keys),
        "keyframes_registered": len(registered_kfs),
        "keyframes_rejected_clay": rejected_kfs,
        "keyframes_skipped_over_cap": skipped_over_cap,
        "files_copied": files_copied,
        "keyframes": registered_kfs,
    }
