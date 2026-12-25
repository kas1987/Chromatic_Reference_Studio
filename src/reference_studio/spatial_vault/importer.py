"""Non-destructive importer for existing D:\\.116_Ref_Media rigs & rendered passes."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from reference_studio.acts import CANONICAL_ACTS
from reference_studio.path_guard import safe_output_path
from reference_studio.spatial_vault.clay_validator import validate_clay_glb
from reference_studio.spatial_vault.dedup import DEFAULT_DHASH_THRESHOLD, compute_depth_dhash
from reference_studio.spatial_vault.schema import (
    DEFAULT_VAULT_SUBDIR,
    SpatialVaultDB,
    normalize_rel_path,
    sha256_file,
)

LEGACY_BUCKET_MAP: dict[str, str] = {
    "templates/surface": "body_only",
    "surface": "body_only",
    "partner": "one_site_penetration",
    "body_only": "body_only",
    "solo": "solo",
    "oral": "oral",
    "hands_and_feet": "hands_and_feet",
    "one_site_penetration": "one_site_penetration",
    "multi_insertion": "multi_insertion",
    "fluid_result": "fluid_result",
}

_QUADRANT_RE = re.compile(r"^(q[1-4])$", re.IGNORECASE)
_POSE_SUBDIRS = frozenset({"stand", "lean", "all-fours", "side-lie"})


def map_interaction_bucket(raw_bucket: str | None) -> str:
    """Map legacy rig_presets.json buckets into one of the 7 CANONICAL_ACTS."""
    key = str(raw_bucket or "").strip().lower().replace("\\", "/")
    mapped = LEGACY_BUCKET_MAP.get(key)
    if mapped and mapped in CANONICAL_ACTS:
        return mapped
    if key in CANONICAL_ACTS:
        return key
    return "body_only"


def _copy_if_needed(src: Path, dst: Path, *, dry_run: bool) -> bool:
    """Copy src to dst without modifying src. Returns True if copied."""
    if dst.exists():
        if dst.is_file() and sha256_file(src) == sha256_file(dst):
            return False
        raise FileExistsError(f"Vault destination already contains different data: {dst}")
    if not dry_run:
        dst.parent.mkdir(parents=True, exist_ok=True)
        with src.open("rb") as source, dst.open("xb") as target:
            shutil.copyfileobj(source, target)
    return True


def media_path(root: Path, raw: str) -> Path:
    """Legacy sidecars can use absolute paths, but only below the media root."""
    path = Path(raw)
    if path.is_absolute():
        raw = path.relative_to(root).as_posix()
    return safe_output_path(root, raw)


def _normalize_pose_dir(raw_pose: str | None) -> str:
    pose = str(raw_pose or "").strip().lower().replace("_", "-")
    if pose in _POSE_SUBDIRS:
        return pose
    return "unclassified"


def _infer_preset_id(rig_stem: str, tag_rig_id: str) -> str:
    prefix = f"{rig_stem}_"
    if tag_rig_id.startswith(prefix):
        return tag_rig_id[len(prefix) :]
    return tag_rig_id


def import_existing_assets(
    ref_media_root: str | Path,
    *,
    vault_root: str | Path | None = None,
    dry_run: bool = False,
    dedup_threshold: int = DEFAULT_DHASH_THRESHOLD,
    written_by: str = "init_spatial_vault",
) -> dict[str, Any]:
    """Initialize spatial_vault.db and non-destructively import existing rigs & renders."""
    media_root = Path(ref_media_root).resolve()
    target_vault = (
        Path(vault_root).resolve()
        if vault_root is not None
        else safe_output_path(media_root, DEFAULT_VAULT_SUBDIR)
    )
    if not 0 <= dedup_threshold <= 64:
        raise ValueError("Invalid dHash threshold")
    db = SpatialVaultDB(target_vault)

    report: dict[str, Any] = {
        "ref_media_root": str(media_root),
        "vault_root": str(target_vault),
        "dry_run": dry_run,
        "rigs_discovered": 0,
        "rigs_inserted": 0,
        "rigs_updated": 0,
        "rigs_verified": 0,
        "rigs_unverified": [],
        "passes_discovered": 0,
        "passes_inserted": 0,
        "passes_updated": 0,
        "passes_skipped_duplicate": [],
        "passes_missing_files": [],
        "files_copied": 0,
    }

    if not dry_run:
        db.initialize()

    rigs_src_dir = safe_output_path(media_root, "assets/rigs")
    manifest_by_stem: dict[str, dict[str, Any]] = {}
    manifest_path = safe_output_path(rigs_src_dir, "extracted_rigs_manifest.json")
    if manifest_path.is_file():
        try:
            raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(raw_manifest, list):
                for item in raw_manifest:
                    if isinstance(item, dict) and item.get("rig_stem"):
                        manifest_by_stem[str(item["rig_stem"])] = item
        except (OSError, json.JSONDecodeError):
            pass

    # Map original source filename stem -> (rig_id, quadrant_fit) for linking depth_tags sidecars.
    stem_to_rig_id: dict[str, str] = {}

    if rigs_src_dir.is_dir():
        for glb_src in sorted(rigs_src_dir.glob("*.glb")):
            glb_src = safe_output_path(rigs_src_dir, glb_src.name)
            report["rigs_discovered"] += 1
            stem = glb_src.stem
            quad_match = _QUADRANT_RE.match(stem)

            if quad_match:
                quad_fit = quad_match.group(1).upper()
                rig_id = f"rig_quadrant_{quad_fit.lower()}"
                source_type = "parametric_quadrant"
                interaction_bucket = "body_only"
                pose_tag = "stand"
                source_image_sha256 = None
                dst_rel = Path("01_meshes_3d") / "parametric_quadrants" / glb_src.name
                evidence = f"legacy_import:assets/rigs/{glb_src.name}"
            else:
                meta = manifest_by_stem.get(stem, {})
                quad_fit = "unassigned"
                rig_id = f"rig_{stem}"
                source_type = "hmr2_extract"
                raw_pose = str(meta.get("pose") or "stand")
                pose_tag = "unclassified" if raw_pose in ("", "pose") else raw_pose.lower()
                interaction_bucket = map_interaction_bucket(
                    meta.get("interaction_bucket") or "solo"
                )
                source_image_sha256 = str(meta["sha256"]) if meta.get("sha256") else None
                pose_dir = _normalize_pose_dir(pose_tag)
                dst_rel = Path("01_meshes_3d") / "single_subject" / pose_dir / glb_src.name
                evidence = f"legacy_import:assets/rigs/{glb_src.name}"

            dst_glb = safe_output_path(target_vault, dst_rel.as_posix())
            if not dry_run:
                canonical_id = db.rig_for_mesh(sha256_file(glb_src))
                if canonical_id and canonical_id != rig_id:
                    stem_to_rig_id[stem] = canonical_id
                    continue
            if _copy_if_needed(glb_src, dst_glb, dry_run=dry_run):
                report["files_copied"] += 1

            validation = validate_clay_glb(glb_src)
            if validation.is_verified:
                report["rigs_verified"] += 1
            else:
                report["rigs_unverified"].append(
                    {"rig_id": rig_id, "file": glb_src.name, "reasons": list(validation.reasons)}
                )

            stem_to_rig_id[stem] = rig_id

            if not dry_run:
                mesh_sha = sha256_file(dst_glb)
                status = db.register_rig(
                    rig_id=rig_id,
                    mesh_sha256=mesh_sha,
                    glb_rel_path=normalize_rel_path(target_vault, dst_glb),
                    source_type=source_type,
                    source_image_sha256=source_image_sha256,
                    quadrant_fit=quad_fit,
                    interaction_bucket=interaction_bucket,
                    pose_tag=pose_tag,
                    subject_count=1,
                    height_m=validation.height_m,
                    is_verified=validation.is_verified,
                    written_by=written_by,
                    source_evidence=evidence,
                    confidence_tier=validation.confidence_tier,
                )
                if status == "inserted":
                    report["rigs_inserted"] += 1
                else:
                    report["rigs_updated"] += 1

    # Import rendered passes from maps/depth_tags/*.json that reference an imported rig.
    tags_src_dir = safe_output_path(media_root, "maps/depth_tags")
    if tags_src_dir.is_dir():
        for tag_path in sorted(tags_src_dir.glob("*.json")):
            tag_path = safe_output_path(tags_src_dir, tag_path.name)
            try:
                payload = json.loads(tag_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(payload, dict) or not payload.get("source_mesh"):
                continue

            src_mesh_stem = Path(str(payload["source_mesh"])).stem
            rig_id = stem_to_rig_id.get(src_mesh_stem)
            if not rig_id:
                continue

            report["passes_discovered"] += 1
            tag_rig_id = str(payload.get("rig_id") or tag_path.stem)
            preset_id = _infer_preset_id(src_mesh_stem, tag_rig_id)
            canonical_bucket = map_interaction_bucket(payload.get("bucket"))

            paths_obj = payload.get("paths") or {}
            if not isinstance(paths_obj, dict) or not all(
                paths_obj.get(key) for key in ("depth_16bit", "normal_map")
            ):
                report["passes_missing_files"].append({"tag": tag_path.name})
                continue
            depth_src = media_path(media_root, str(paths_obj["depth_16bit"]))
            normal_src = media_path(media_root, str(paths_obj["normal_map"]))
            for image, kind in ((depth_src, "depth"), (normal_src, "normal")):
                if (
                    not image.is_relative_to(media_root / "maps" / kind)
                    or image.suffix.lower() != ".png"
                ):
                    raise ValueError(f"Invalid {kind} map path")
            if not depth_src.is_file() or not normal_src.is_file():
                report["passes_missing_files"].append(
                    {
                        "tag": tag_path.name,
                        "depth_exists": depth_src.is_file(),
                        "normal_exists": normal_src.is_file(),
                    }
                )
                continue

            dst_depth = safe_output_path(
                target_vault, f"maps/depth/{canonical_bucket}/{depth_src.name}"
            )
            dst_normal = safe_output_path(
                target_vault, f"maps/normal/{canonical_bucket}/{normal_src.name}"
            )
            dst_tag = safe_output_path(target_vault, f"maps/depth_tags/{tag_path.name}")

            depth_dhash = compute_depth_dhash(depth_src)
            cam = payload.get("camera_intrinsics") or {}
            metrics = payload.get("spatial_metrics") or {}
            pass_id = f"{rig_id}__{preset_id}"

            if not dry_run:
                dup = db.find_duplicate_pass(
                    rig_id=rig_id,
                    preset_id=preset_id,
                    depth_dhash=depth_dhash,
                    threshold=dedup_threshold,
                )
                if dup:
                    report["passes_skipped_duplicate"].append(
                        {"pass_id": pass_id, "duplicate_of": dup}
                    )
                    continue
            for source, dest in ((depth_src, dst_depth), (normal_src, dst_normal)):
                report["files_copied"] += int(_copy_if_needed(source, dest, dry_run=dry_run))

            if not dry_run:
                depth_rel = normalize_rel_path(target_vault, dst_depth)
                normal_rel = normalize_rel_path(target_vault, dst_normal)
                tag_rel = normalize_rel_path(target_vault, dst_tag)

                # Write portable vault-relative sidecar JSON without mutating original.
                vault_sidecar = dict(payload)
                vault_sidecar["canonical_bucket"] = canonical_bucket
                vault_sidecar["rig_id"] = rig_id
                vault_sidecar["preset_id"] = preset_id
                vault_sidecar["depth_dhash"] = depth_dhash
                vault_sidecar["paths"] = {
                    "depth_16bit_rel_path": depth_rel,
                    "normal_map_rel_path": normal_rel,
                }
                dst_tag.parent.mkdir(parents=True, exist_ok=True)
                if dst_tag.exists():
                    if json.loads(dst_tag.read_text(encoding="utf-8")) != vault_sidecar:
                        raise FileExistsError(f"Conflicting vault sidecar: {dst_tag}")
                else:
                    with dst_tag.open("x", encoding="utf-8") as handle:
                        handle.write(json.dumps(vault_sidecar, indent=2) + "\n")

                status, dup_info = db.register_rendered_pass(
                    pass_id=pass_id,
                    rig_id=rig_id,
                    preset_id=preset_id,
                    focal_mm=float(cam.get("focal_mm", 50.0)),
                    camera_pitch_deg=float(cam.get("pitch_deg", 0.0)),
                    camera_yaw_deg=float(cam.get("yaw_deg", 0.0)),
                    foreground_fill_pct=float(metrics.get("foreground_fill_pct", 0.0)),
                    foreshortening_ratio=float(metrics.get("foreshortening_ratio", 1.0)),
                    depth_16bit_rel_path=depth_rel,
                    normal_map_rel_path=normal_rel,
                    depth_tag_rel_path=tag_rel,
                    depth_dhash=depth_dhash,
                    dedup_threshold=dedup_threshold,
                )
                if status == "inserted":
                    report["passes_inserted"] += 1
                elif status == "updated":
                    report["passes_updated"] += 1
                elif status == "skipped_duplicate":
                    report["passes_skipped_duplicate"].append(
                        {"pass_id": pass_id, "duplicate_of": dup_info}
                    )

    if not dry_run:
        report["ledger_summary"] = db.summary()
    return report
