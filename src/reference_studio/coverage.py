"""CPU profile coverage ledger and blueprint/evidence coverage reporting."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .acts import CANONICAL_ACTS
from .library import ReferenceLibrary, default_ref_lib_root
from .validator import audit_blueprint_coverage

WRITTEN_BY = "reference_studio.coverage"
SCHEMA = "chromatic.profile_coverage.v1"
DEFAULT_GENERAL_TARGET_MAX = 100

_DRIVE_ANCHOR = Path(__file__).resolve().anchor or "D:\\"
DEFAULT_ATLAS_PROFILES_ROOT: Path = (
    Path(_DRIVE_ANCHOR) / ".101_Persona_Metadata_Atlas" / ".01_Active_Atlas_Profiles"
)

_ACT_CANVAS_GUIDES: dict[str, dict[str, str]] = {
    "body_only": {
        "default_layer": "pose",
        "recommended_mode": "underlay",
        "default_depth_plane": "midground",
        "bus_guidance": (
            "Keep Z3 Identity/Anat clean (<= 1.50) and let Face/Ptosis carry likeness rather "
            "than action LoRAs."
        ),
    },
    "solo": {
        "default_layer": "pose",
        "recommended_mode": "underlay_and_stamp",
        "default_depth_plane": "foreground",
        "bus_guidance": (
            "Push caption to KREA_BUS action slot; keep Z2 Pose/Scaffold active and avoid "
            "competing hand clauses."
        ),
    },
    "oral": {
        "default_layer": "pose",
        "recommended_mode": "underlay_and_stamp",
        "default_depth_plane": "foreground",
        "bus_guidance": (
            "Write a photographic action sentence into KREA_BUS action (not Atlas tags); keep "
            "Z2 Pose/Scaffold active and Z3 Identity/Anat <= 1.50 so likeness holds."
        ),
    },
    "hands_and_feet": {
        "default_layer": "pose",
        "recommended_mode": "underlay_and_stamp",
        "default_depth_plane": "foreground",
        "bus_guidance": (
            "Write a photographic action sentence into KREA_BUS action (not Atlas tags); note "
            "Handjob/Footjob frames need explicit wrist/ankle contact in Z2."
        ),
    },
    "one_site_penetration": {
        "default_layer": "pose",
        "recommended_mode": "underlay_and_stamp",
        "default_depth_plane": "midground",
        "bus_guidance": (
            "Push caption to KREA_BUS action slot; cap character Z1 Framing <= 0.80 so framing "
            "obeys the sketched pose."
        ),
    },
    "multi_insertion": {
        "default_layer": "depth",
        "recommended_mode": "underlay_and_stamp",
        "default_depth_plane": "midground",
        "bus_guidance": (
            "Push caption to KREA_BUS action slot; enforce wide/side framing and keep Z3 "
            "Identity below 1.50 to prevent body merging."
        ),
    },
    "fluid_result": {
        "default_layer": "depth",
        "recommended_mode": "underlay",
        "default_depth_plane": "foreground",
        "bus_guidance": (
            "Push caption to KREA_BUS action slot; keep Z5 Light/Finish <= 1.15 so skin and "
            "fluid highlights stay natural."
        ),
    },
}


def resolve_atlas_profiles_root(explicit_root: str | Path | None = None) -> Path | None:
    """Resolve `.01_Active_Atlas_Profiles` via explicit arg, env vars, or drive anchor."""
    if explicit_root is not None and str(explicit_root).strip():
        cand = Path(str(explicit_root).strip())
        return cand if cand.is_dir() else None
    for env_key in ("CHROMATIC_ATLAS_PROFILES_ROOT", "ATLAS_PROFILES_ROOT"):
        env_val = os.environ.get(env_key, "").strip()
        if env_val:
            cand = Path(env_val)
            return cand if cand.is_dir() else None
    return DEFAULT_ATLAS_PROFILES_ROOT if DEFAULT_ATLAS_PROFILES_ROOT.is_dir() else None


def _has_nonempty_lane_review(entry: Path) -> bool:
    lr = entry / "media" / "images" / "lane_review"
    if not lr.is_dir():
        return False
    try:
        return next(lr.iterdir(), None) is not None
    except OSError:
        return False


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone()
    return row is not None


def coverage_band(count: int, target_min: int, target_max: int) -> str:
    """Map a plate count onto the act_groups target band."""
    if count <= 0:
        return "absent"
    if count < target_min:
        return "short"
    if count > target_max:
        return "overkill"
    return "in_band"


def _confidence(
    value: Any,
    *,
    confidence: str,
    reliable: bool,
    source: str,
) -> dict[str, Any]:
    if confidence == "abstained":
        return {"value": None, "confidence": "abstained", "reliable": False, "source": source}
    return {"value": value, "confidence": confidence, "reliable": reliable, "source": source}


def _row(
    *,
    slug: str | None,
    link: str,
    atlas_lane_review: bool,
    shoot_counts: dict[str, int],
    catalog_counts: dict[str, int],
    lane_acts: set[str],
    targets: dict[str, tuple[int, int]],
    source_evidence: str,
    extra_flags: list[str],
    general_target_max: int = DEFAULT_GENERAL_TARGET_MAX,
) -> dict[str, Any]:
    acts: dict[str, Any] = {}
    flags = list(extra_flags)
    general_total = 0
    best_total = 0
    is_pooled = slug is None
    for act, (tmin, tmax) in targets.items():
        general = int(shoot_counts.get(act, 0))
        best = int(catalog_counts.get(act, 0))
        general_total += general
        best_total += best
        gen_max = max(tmax, general_target_max)
        if is_pooled:
            general_band = "pooled" if general > 0 else "absent"
            best_band = "pooled" if best > 0 else "absent"
        else:
            general_band = coverage_band(general, tmin, gen_max)
            best_band = coverage_band(best, tmin, tmax)
        acts[act] = {
            "target_min": tmin,
            "target_max": tmax,
            "general_target_max": gen_max,
            "general": general,
            "general_band": general_band,
            "best": best,
            "best_band": best_band,
        }
        if not is_pooled:
            if general_band == "short":
                flags.append("general_short")
            elif general_band == "overkill":
                flags.append("general_overkill")
            if best_band == "short":
                flags.append("best_short")
            elif best_band == "overkill":
                flags.append("best_overkill")

    if general_total == 0 and best_total == 0:
        flags.append("no_reference_plates")

    tagged = {act for act, n in list(shoot_counts.items()) + list(catalog_counts.items()) if n > 0}
    untested = sorted(
        act for act in lane_acts if act in CANONICAL_ACTS and act not in tagged and act in targets
    )
    if untested:
        flags.append("untested_lane_use")

    return {
        "schema": SCHEMA,
        "written_by": WRITTEN_BY,
        "source_evidence": source_evidence,
        "confidence_tier": "verified_cpu",
        "supersedes_id": None,
        "atlas_slug": slug,
        "atlas_link": _confidence(
            link if link != "abstained" else None,
            confidence="high" if link != "abstained" else "abstained",
            reliable=link == "linked",
            source="atlas_directory" if link != "abstained" else "missing_slug",
        ),
        "atlas_lane_review": atlas_lane_review,
        "general_plates": general_total,
        "best_plates": best_total,
        "acts": acts,
        "tagged_acts": sorted(tagged & set(targets)),
        "untested_lane_uses": [
            _confidence(act, confidence="medium", reliable=False, source="shoot_lanes")
            for act in untested
        ],
        "flags": sorted(set(flags)),
    }


def build_profile_coverage(
    *,
    shoot_counts: dict[str, dict[str, int]],
    catalog_counts: dict[str, dict[str, int]],
    lane_acts: dict[str, set[str]],
    atlas_slugs: set[str],
    lane_review_slugs: set[str],
    targets: dict[str, tuple[int, int]],
    source_evidence: str,
    general_target_max: int = DEFAULT_GENERAL_TARGET_MAX,
) -> list[dict[str, Any]]:
    """Join plate counts to Atlas folders and score each act against its target."""
    slugs = set(shoot_counts) | set(catalog_counts) | set(atlas_slugs) | set(lane_acts)
    slugs.discard("")
    rows: list[dict[str, Any]] = []

    untagged_catalog = sum(catalog_counts.get("", {}).values())
    if untagged_catalog:
        rows.append(
            _row(
                slug=None,
                link="abstained",
                atlas_lane_review=False,
                shoot_counts={},
                catalog_counts=catalog_counts.get("", {}),
                lane_acts=set(),
                targets=targets,
                source_evidence=source_evidence,
                extra_flags=["untagged_catalog"],
                general_target_max=general_target_max,
            )
        )

    for slug in sorted(slugs, key=str.lower):
        on_disk = slug in atlas_slugs
        rows.append(
            _row(
                slug=slug,
                link="linked" if on_disk else "name_only",
                atlas_lane_review=slug in lane_review_slugs,
                shoot_counts=shoot_counts.get(slug, {}),
                catalog_counts=catalog_counts.get(slug, {}),
                lane_acts=lane_acts.get(slug, set()),
                targets=targets,
                source_evidence=source_evidence,
                extra_flags=[] if on_disk else ["atlas_missing"],
                general_target_max=general_target_max,
            )
        )
    return rows


def load_library_coverage(db_path: Path, atlas_root: Path | None) -> list[dict[str, Any]]:
    """Read the reference library and Atlas folders. No image decode and no GPU."""
    conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        targets = (
            {
                str(r["act_group"]): (int(r["target_min"]), int(r["target_max"]))
                for r in conn.execute("SELECT act_group, target_min, target_max FROM act_groups")
            }
            if _table_exists(conn, "act_groups")
            else {act: (3, 5) for act in CANONICAL_ACTS}
        )
        shoot_counts: dict[str, dict[str, int]] = {}
        if _table_exists(conn, "shoot_plates"):
            for r in conn.execute(
                "SELECT atlas_profile, act_group, COUNT(*) AS c FROM shoot_plates GROUP BY 1, 2"
            ):
                shoot_counts.setdefault(str(r["atlas_profile"] or ""), {})[str(r["act_group"])] = (
                    int(r["c"])
                )

        catalog_counts: dict[str, dict[str, int]] = {}
        if _table_exists(conn, "plates"):
            for r in conn.execute(
                "SELECT source_profile, act_group, COUNT(*) AS c FROM plates GROUP BY 1, 2"
            ):
                prof_counts = catalog_counts.setdefault(str(r["source_profile"] or ""), {})
                prof_counts[str(r["act_group"])] = int(r["c"])

        lane_acts: dict[str, set[str]] = {}
        if _table_exists(conn, "shoots") and _table_exists(conn, "shoot_plates"):
            shoots = conn.execute(
                """
                SELECT s.lanes_json,
                       (SELECT atlas_profile FROM shoot_plates p
                        WHERE p.shoot_key = s.shoot_key LIMIT 1) AS atlas
                FROM shoots s
                """
            )
            for r in shoots:
                slug = str(r["atlas"] or "")
                if not slug:
                    continue
                try:
                    lanes = json.loads(r["lanes_json"] or "[]")
                except json.JSONDecodeError:
                    lanes = []
                lane_acts.setdefault(slug, set()).update(str(x) for x in lanes)
    finally:
        conn.close()

    atlas_slugs: set[str] = set()
    lane_review: set[str] = set()
    if atlas_root is not None and atlas_root.is_dir():
        for p in sorted(atlas_root.iterdir(), key=lambda item: item.name.lower()):
            if not p.is_dir() or p.name.startswith("."):
                continue
            atlas_slugs.add(p.name)
            if _has_nonempty_lane_review(p):
                lane_review.add(p.name)

    return build_profile_coverage(
        shoot_counts=shoot_counts,
        catalog_counts=catalog_counts,
        lane_acts=lane_acts,
        atlas_slugs=atlas_slugs,
        lane_review_slugs=lane_review,
        targets=targets,
        source_evidence=str(db_path),
    )


def write_profile_coverage_ledger(
    library_root: Path | None = None,
    *,
    atlas_root: Path | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Compute profile coverage ledger and write `profile_coverage.jsonl`."""
    lib = ReferenceLibrary(ref_lib_root=library_root, db_path=db_path)
    eff_atlas = atlas_root if atlas_root is not None else resolve_atlas_profiles_root()
    rows = lib.load_coverage(eff_atlas, refresh=True)
    out = lib.coverage_jsonl_path
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    linked = sum(1 for r in rows if (r.get("atlas_link") or {}).get("value") == "linked")
    used = [r for r in rows if r.get("general_plates") or r.get("best_plates")]
    lane = sum(1 for r in used if r.get("atlas_lane_review"))
    best_over = sum(1 for r in used if "best_overkill" in r.get("flags", ()))
    best_in = sum(
        1
        for r in used
        if any(a.get("best_band") == "in_band" for a in (r.get("acts") or {}).values())
    )
    return {
        "profiles": len(rows),
        "used_in_library": len(used),
        "atlas_linked_folders": linked,
        "used_with_lane_review": lane,
        "general_overkill": sum(1 for r in rows if "general_overkill" in r.get("flags", ())),
        "best_overkill": best_over,
        "best_in_band": best_in,
        "untested_lane_use": sum(1 for r in rows if "untested_lane_use" in r.get("flags", ())),
        "out": str(out),
    }


def _load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _pct(num: int, den: int) -> str:
    if den <= 0:
        return "0%"
    return f"{round(100 * num / den)}%"


def _suggest_shoot_candidates(
    slot_id: str,
    kind: str,
    shoots_rows: list[sqlite3.Row],
) -> str:
    """Match missing blueprint slots against ingested shoot albums' lanes/titles."""
    token = slot_id.split("/")[-1]
    hits: list[str] = []
    for row in shoots_rows:
        if int(row["plates_on_disk"] or 0) <= 0:
            continue
        shoot_key = str(row["shoot_key"])
        act_grp = str(row["canonical_act_group"] or "")
        lanes = str(row["lanes_json"] or "").lower()
        title = str(row["title"] or "").lower()

        matched = False
        if kind == "pose":
            if shoot_key == "yoga_poses":
                matched = True
            elif "camera_angles" in lanes or "high_res_art_nude" in lanes:
                matched = True
        elif kind == "framing":
            if token == "pov_angle" and "pse_pov" in lanes:
                matched = True
            elif token != "pov_angle" and "camera_angles" in lanes:
                matched = True
        elif kind == "lighting":
            if any(k in lanes for k in ("high_res_art_nude", "camera_angles", "bust_anatomy")):
                matched = True
        elif kind == "setting":
            if token in ("bedroom", "hotel_room") and act_grp in (
                "body_only",
                "one_site_penetration",
            ):
                matched = True
        elif kind == "styling":
            if "high_res_art_nude" in lanes or "lingerie" in lanes or "bust_anatomy" in lanes:
                matched = True
        elif kind == "expression":
            if any(k in lanes for k in ("pse_pov", "penis_worship", "high_res_art_nude")):
                matched = True
        elif kind == "stress":
            if token in ("limb_overlap", "multi_body_depth") and act_grp == "multi_insertion":
                matched = True
            elif token == "hands_grip" and (
                "penis_worship" in lanes or act_grp == "hands_and_feet"
            ):
                matched = True
        elif kind == "visual_act":
            if token in title or token in lanes:
                matched = True

        if matched:
            hits.append(f"`{shoot_key}` ({row['plates_on_disk']})")
    return ", ".join(hits[:4]) if hits else "_No ingested shoot match (needs new source)_"


def generate_coverage_report(
    library_root: Path | None = None,
    *,
    output_path: Path | None = None,
) -> Path:
    """Analyze reference_library.db + index.json + taxonomy_blueprint.json and write report."""
    root = (library_root or default_ref_lib_root()).resolve()
    db_path = root / "reference_library.db"
    if not db_path.is_file():
        raise FileNotFoundError(f"reference_library.db not found at {db_path}")

    blueprint = _load_json(root / "taxonomy_blueprint.json")
    index_data = _load_json(root / "index.json")
    items = index_data.get("items") if isinstance(index_data.get("items"), list) else []
    cov = audit_blueprint_coverage(
        blueprint, items, blueprint_label=str(root / "taxonomy_blueprint.json")
    )
    slot_rows = cov["slots"] if cov else []

    empty_cat = {"total": 0, "pose_n": 0, "depth_n": 0, "outline_n": 0, "uniq_sha": 0}
    empty_shoot = {
        "total": 0,
        "pose_n": 0,
        "depth_n": 0,
        "outline_n": 0,
        "in_catalog": 0,
        "hires_n": 0,
        "thumb_n": 0,
        "uniq_sha": 0,
    }

    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        has_plates = _table_exists(conn, "plates")
        has_shoot_plates = _table_exists(conn, "shoot_plates")
        has_shoots = _table_exists(conn, "shoots")

        cat_stats = (
            dict(
                conn.execute(
                    """
                    SELECT COUNT(*) AS total,
                           SUM(CASE WHEN pose_file != '' THEN 1 ELSE 0 END) AS pose_n,
                           SUM(CASE WHEN depth_file != '' THEN 1 ELSE 0 END) AS depth_n,
                           SUM(CASE WHEN outline_file != '' THEN 1 ELSE 0 END) AS outline_n,
                           COUNT(DISTINCT sha256) AS uniq_sha
                    FROM plates
                    """
                ).fetchone()
            )
            if has_plates
            else empty_cat
        )

        shoot_stats = (
            dict(
                conn.execute(
                    """
                    SELECT COUNT(*) AS total,
                           SUM(CASE WHEN pose_file != '' THEN 1 ELSE 0 END) AS pose_n,
                           SUM(CASE WHEN depth_file != '' THEN 1 ELSE 0 END) AS depth_n,
                           SUM(CASE WHEN outline_file != '' THEN 1 ELSE 0 END) AS outline_n,
                           SUM(
                               CASE WHEN catalog_file != '' AND catalog_file IS NOT NULL
                               THEN 1 ELSE 0 END
                           ) AS in_catalog,
                           SUM(CASE WHEN MIN(width, height) >= 512 THEN 1 ELSE 0 END) AS hires_n,
                           SUM(
                               CASE WHEN MIN(width, height) > 0 AND MIN(width, height) < 512
                               THEN 1 ELSE 0 END
                           ) AS thumb_n,
                           COUNT(DISTINCT sha256) AS uniq_sha
                    FROM shoot_plates
                    """
                ).fetchone()
            )
            if has_shoot_plates
            else empty_shoot
        )

        overlap_sha = (
            int(
                conn.execute(
                    """
                    SELECT COUNT(DISTINCT sp.sha256)
                    FROM shoot_plates sp
                    INNER JOIN plates p ON p.sha256 = sp.sha256
                    """
                ).fetchone()[0]
                or 0
            )
            if (has_plates and has_shoot_plates)
            else 0
        )

        shoots_rows = (
            conn.execute(
                """
                SELECT s.album_id, s.shoot_key, s.title, s.status, s.plates_on_disk,
                       s.canonical_act_group, s.lanes_json,
                       COUNT(sp.id) AS indexed_plates,
                       SUM(CASE WHEN sp.pose_file != '' THEN 1 ELSE 0 END) AS pose_n,
                       SUM(CASE WHEN sp.depth_file != '' THEN 1 ELSE 0 END) AS depth_n,
                       SUM(CASE WHEN sp.outline_file != '' THEN 1 ELSE 0 END) AS outline_n,
                       SUM(
                           CASE WHEN MIN(sp.width, sp.height) >= 512 THEN 1 ELSE 0 END
                       ) AS hires_n,
                       SUM(
                           CASE WHEN MIN(sp.width, sp.height) > 0
                                AND MIN(sp.width, sp.height) < 512
                           THEN 1 ELSE 0 END
                       ) AS thumb_n,
                       MAX(sp.atlas_profile) AS atlas_profile,
                       MIN(MIN(sp.width, sp.height)) AS min_short,
                       MAX(sp.width) AS max_w
                FROM shoots s
                LEFT JOIN shoot_plates sp ON sp.album_id = s.album_id
                GROUP BY s.album_id
                ORDER BY s.canonical_act_group, s.plates_on_disk DESC, s.shoot_key
                """
            ).fetchall()
            if (has_shoots and has_shoot_plates)
            else []
        )

        cat_by_act = (
            {
                r["act_group"]: dict(r)
                for r in conn.execute(
                    """
                    SELECT act_group,
                           COUNT(*) AS n,
                           SUM(CASE WHEN pose_file != '' THEN 1 ELSE 0 END) AS pose_n,
                           SUM(CASE WHEN depth_file != '' THEN 1 ELSE 0 END) AS depth_n,
                           SUM(CASE WHEN outline_file != '' THEN 1 ELSE 0 END) AS outline_n
                    FROM plates
                    GROUP BY act_group
                    """
                ).fetchall()
            }
            if has_plates
            else {}
        )

        shoot_by_act = (
            {
                r["act_group"]: dict(r)
                for r in conn.execute(
                    """
                    SELECT act_group,
                           COUNT(*) AS n,
                           COUNT(DISTINCT shoot_key) AS shoot_n,
                           SUM(CASE WHEN pose_file != '' THEN 1 ELSE 0 END) AS pose_n,
                           SUM(CASE WHEN depth_file != '' THEN 1 ELSE 0 END) AS depth_n,
                           SUM(CASE WHEN outline_file != '' THEN 1 ELSE 0 END) AS outline_n
                    FROM shoot_plates
                    GROUP BY act_group
                    """
                ).fetchall()
            }
            if has_shoot_plates
            else {}
        )

        shoot_albums_by_act: dict[str, list[str]] = defaultdict(list)
        for r in shoots_rows:
            if int(r["indexed_plates"] or 0) > 0:
                grp = str(r["canonical_act_group"] or "body_only")
                shoot_albums_by_act[grp].append(f"`{r['shoot_key']}` ({r['indexed_plates']})")
    finally:
        conn.close()

    cat_total = int(cat_stats["total"] or 0)
    shoot_total = int(shoot_stats["total"] or 0)
    combined_total = cat_total + shoot_total

    now_str = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    out_file = output_path or (root / "COVERAGE_EVIDENCE_REPORT.md")

    cat_pose = int(cat_stats["pose_n"] or 0)
    cat_depth = int(cat_stats["depth_n"] or 0)
    cat_out = int(cat_stats["outline_n"] or 0)
    sh_pose = int(shoot_stats["pose_n"] or 0)
    sh_depth = int(shoot_stats["depth_n"] or 0)
    sh_out = int(shoot_stats["outline_n"] or 0)
    sh_hi = int(shoot_stats["hires_n"] or 0)
    sh_th = int(shoot_stats["thumb_n"] or 0)
    combined_uniq = cat_total + int(shoot_stats["uniq_sha"] or 0) - overlap_sha

    lines: list[str] = [
        "# Reference Library & Shoots Evidence Coverage Report",
        "",
        f"Generated: `{now_str}`  ",
        "Database: `reference_library.db` + `reference_shoots.db`  ",
        (
            f"Catalog gold minimum: `{blueprint.get('target_min', 3)}`–"
            f"`{blueprint.get('target_max', 5)}` curated plates per taxonomy slot."
        ),
        "",
        "## 1. Executive Inventory & Map Readiness",
        "",
        (
            "| Collection | Plates | Unique SHA-256 | Pose Maps (DWPose) "
            "| Depth Maps (DA3) | Outlines (CPU DoG) |"
        ),
        "|---|---:|---:|---:|---:|---:|",
        (
            f"| Curated `catalog/` | {cat_total} | {int(cat_stats['uniq_sha'] or 0)} | "
            f"{cat_pose} ({_pct(cat_pose, cat_total)}) | "
            f"{cat_depth} ({_pct(cat_depth, cat_total)}) | "
            f"{cat_out} ({_pct(cat_out, cat_total)}) |"
        ),
        (
            f"| Raw/Ingested `shoots/` | {shoot_total} | {int(shoot_stats['uniq_sha'] or 0)} | "
            f"{sh_pose} ({_pct(sh_pose, shoot_total)}) | "
            f"{sh_depth} ({_pct(sh_depth, shoot_total)}) | "
            f"{sh_out} ({_pct(sh_out, shoot_total)}) |"
        ),
        (
            f"| **Unified `all_media`** | **{combined_total}** | **~{combined_uniq}** | "
            f"**{cat_pose + sh_pose}** | "
            f"**{cat_depth + sh_depth}** | "
            f"**{cat_out + sh_out}** |"
        ),
        "",
        (
            f"- **SHA-256 catalog/shoot overlap:** `{overlap_sha}` unique files from "
            "`shoots/` are already promoted into `catalog/`."
        ),
        (
            (
                f"- **Blueprint slots met (catalog-only):** "
                f"`{cov['slots_met']} / {cov['slots_total']} "
                f"({_pct(cov['slots_met'], cov['slots_total'])}`."
            )
            if cov
            else "- Blueprint unavailable."
        ),
        (
            f"- **Resolution quality gate (`>= 512px` short side):** "
            f"`{sh_hi} / {shoot_total}` shoot plates pass the 512px floor; "
            f"**`{sh_th}` plates are `< 512px` thumbnails only** and must be re-scraped "
            "at full resolution before catalog promotion or GPU DA3 extraction."
        ),
        (
            f"- **Untapped high-res shoots backlog:** `{sh_hi}` high-res shoot plates "
            "have CPU DoG outlines ready (`maps/outline/shoots/`), "
            f"`{shoot_total - sh_depth}` total shoot plates still lack GPU DA3 depth + "
            "DWPose pose maps, and shoots currently carry **album-level** `act_group` "
            "metadata only (no per-plate `visual_act` / `pose` / `framing` / `lighting` "
            "classification yet)."
        ),
        "",
        "### Shoots Album Inventory",
        "",
        (
            "| Shoot Key | Canonical Act | Plates | Hi-Res (>=512px) | Thumbs (<512px) "
            "| Outlines | Pose / Depth | Atlas Link | Max Width | Status |"
        ),
        "|---|---|---:|---:|---:|---:|---:|---|---:|---|",
    ]

    for r in shoots_rows:
        p_n = int(r["pose_n"] or 0)
        d_n = int(r["depth_n"] or 0)
        o_n = int(r["outline_n"] or 0)
        hi_n = int(r["hires_n"] or 0)
        th_n = int(r["thumb_n"] or 0)
        ip = int(r["indexed_plates"] or 0)
        atlas = str(r["atlas_profile"] or "-") or "-"
        max_w = int(r["max_w"] or 0)
        lines.append(
            f"| `{r['shoot_key']}` | `{r['canonical_act_group'] or 'unassigned'}` | {ip} | "
            f"{hi_n} | {th_n} | {o_n}/{ip} | {p_n}/{d_n} | `{atlas}` | "
            f"{max_w}px | `{r['status']}` |"
        )

    lines.extend(
        [
            "",
            "## 2. Canonical Act Group & Visual Act Coverage",
            "",
            "### By Canonical Act Group (7-Bucket Spine)",
            "",
            (
                "| Act Group | Catalog Plates | Catalog Pose/Depth/Outline "
                "| Shoot Plates | Shoots | Available Shoot Sources |"
            ),
            "|---|---:|---:|---:|---:|---|",
        ]
    )

    for act in CANONICAL_ACTS:
        c = cat_by_act.get(act, {"n": 0, "pose_n": 0, "depth_n": 0, "outline_n": 0})
        s = shoot_by_act.get(act, {"n": 0, "shoot_n": 0})
        srcs = ", ".join(shoot_albums_by_act.get(act, [])) or "_None_"
        lines.append(
            f"| `{act}` | {c['n']} | {c['pose_n']}/{c['depth_n']}/{c['outline_n']} | "
            f"{s['n']} | {s['shoot_n']} | {srcs} |"
        )

    lines.extend(
        [
            "",
            "### By Leaf Visual Act (24 Act Slots)",
            "",
            "| Slot | Act Group | Catalog Count | Target | Status | Relevant Shoot Albums |",
            "|---|---|---:|---:|---|---|",
        ]
    )

    visual_slots = [r for r in slot_rows if r["kind"] == "visual_act"]
    zero_visual_acts: list[str] = []
    for row in visual_slots:
        parts = row["id"].split("/")
        act_grp = parts[1] if len(parts) >= 2 else ""
        if row["count"] == 0:
            zero_visual_acts.append(row["id"])
        cand = ", ".join(shoot_albums_by_act.get(act_grp, [])) or "_None_"
        flag = "**MISSING (0)**" if row["count"] == 0 else row["status"]
        lines.append(
            f"| `{row['id']}` | `{act_grp}` | {row['count']} | {row['target']} | {flag} | {cand} |"
        )

    zero_str = ", ".join(f"`{s}`" for s in zero_visual_acts) or "_None_"
    lines.extend(
        [
            "",
            "**Act Evidence Findings:**",
            f"- **Zero-evidence visual acts (`0/3` in `catalog/`):** {zero_str}.",
            (
                "- **`solo` (`solo_masturbation`):** check dedicated shoot coverage if scenes "
                "need varied framing (`close_up`, `high_angle`, `lying_down`)."
            ),
            (
                "- **`fluid_result`:** check oral-ingestion / facial / squirting "
                "raw plates across shoots."
            ),
            (
                "- **`one_site_penetration`:** check vaginal vs anal penetration "
                "balance across raw shoots."
            ),
            "",
            (
                "## 3. Non-Act Taxonomy Axis Gaps "
                "(Poses, Framing, Expressions, Lighting, Settings, Styling, Stress Tests)"
            ),
            "",
            (
                "| Axis Kind | Slots Met | Missing Slots (`0/3`) | Specific Missing Slots "
                "| Candidate Existing Shoot Sources |"
            ),
            "|---|---:|---:|---|---|",
        ]
    )

    by_kind: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in slot_rows:
        if row["kind"] != "visual_act":
            by_kind[row["kind"]].append(row)

    for kind in ("pose", "framing", "expression", "lighting", "setting", "styling", "stress"):
        rows_k = by_kind.get(kind, [])
        met_k = sum(1 for r in rows_k if r["status"] == "complete")
        miss_k = [r for r in rows_k if r["count"] == 0]
        miss_names = ", ".join(f"`{r['id'].split('/')[-1]}`" for r in miss_k) or "_None_"
        sample_cands = (
            _suggest_shoot_candidates(miss_k[0]["id"], kind, shoots_rows)
            if miss_k
            else "_Complete_"
        )
        lines.append(
            f"| `{kind}` | {met_k} / {len(rows_k)} ({_pct(met_k, len(rows_k))}) | "
            f"{len(miss_k)} | {miss_names} | {sample_cands} |"
        )

    lines.extend(
        [
            "",
            "### Axis-by-Axis Gap Detail & Immediate Shoot Remedies",
            "",
        ]
    )
    for kind in ("pose", "framing", "expression", "lighting", "setting", "styling", "stress"):
        rows_k = by_kind.get(kind, [])
        miss_k = [r for r in rows_k if r["count"] == 0]
        if not miss_k:
            continue
        lines.append(f"- **`{kind}` ({len(miss_k)} missing):**")
        for r in miss_k:
            cands = _suggest_shoot_candidates(r["id"], kind, shoots_rows)
            lines.append(f"  - `{r['id']}` (`0/{r['target']}`) -> candidate shoots: {cands}")

    lines.extend(
        [
            "",
            "## 4. Act-Specific Technical Challenges & Control Map Strategy",
            "",
            (
                "| Act Group | Default Map Mode | Key Technical Challenge "
                "| Why OpenPose Alone Fails | Why Depth (DA3) + Outline (DoG) Are Critical "
                "| Krea-2 Bus Guardrail |"
            ),
            "|---|---|---|---|---|---|",
        ]
    )

    challenges = {
        "body_only": (
            "Full-body silhouette, hip tilt, breast volume",
            "Misses spine arch & ribcage tilt; drops occluded limb behind hair/sheets",
            (
                "DA3 separates FG limbs from bed/backdrop; "
                "DoG preserves shoulder/breast/hip silhouette lines"
            ),
        ),
        "solo": (
            "Self-touch reach + finger placement on vulva/breasts",
            "Hand keypoints jitter/collapse when fingers touch thighs or pelvic plane",
            (
                "3-Plane Depth FG isolates forearm/wrist distance from pelvis; "
                "DoG keeps finger/thigh edges crisp"
            ),
        ),
        "oral": (
            "Mouth/lip lock + dual-hand grip occlusion + head angle",
            "2D stick skeletons hallucinate or swap partner hip/head points in tight close-ups",
            (
                "DA3 resolves nose/lips vs shaft/hands depth separation; "
                "DoG outlines preserve jaw contour & finger wrap"
            ),
        ),
        "hands_and_feet": (
            "Digit anatomy, toes/soles, titjob cleavage-to-shaft wrap",
            "Wrist/ankle keypoints lack toe curvature and finger-around-shaft contact geometry",
            (
                "Foreground DoG edges lock finger & toe boundaries; "
                "DA3 keeps palm/breast depth ahead of torso"
            ),
        ),
        "one_site_penetration": (
            "Pelvic junction lock, arched spine, foreground thigh occlusion",
            "Partner pelvis overlap drops hip/knee confidence on camera-far side",
            (
                "DA3 encodes near thigh (FG) vs joined pelvis (MG) vs torso/bed (BG); "
                "DoG preserves spinal arch"
            ),
        ),
        "multi_insertion": (
            "3–4 overlapping bodies, stacked entries, limb entanglement",
            "DWPose frequently merges or swaps limbs across adjacent performers (body soup)",
            (
                "DA3 (`midground` stack + `underlay 0.35`) is mandatory to un-merge layered "
                "bodies; DoG gives limb edges"
            ),
        ),
        "fluid_result": (
            "Open mouth / eye squint / targeted fluid landing surface",
            "Close-up face + off-frame partner yields incomplete skeleton or zero pose detection",
            (
                "Depth FG pins tilted chin/cheek/vulva landing plane while keeping "
                "eye/mouth outline clear for expression"
            ),
        ),
    }

    for act in CANONICAL_ACTS:
        guide = _ACT_CANVAS_GUIDES[act]
        tech, fail_pose, depth_outline = challenges[act]
        mode_str = (
            f"`{guide['default_layer']}` ({guide['recommended_mode']}, "
            f"`{guide['default_depth_plane']}`)"
        )
        bus = guide["bus_guidance"]
        lines.append(f"| `{act}` | {mode_str} | {tech} | {fail_pose} | {depth_outline} | {bus} |")

    lines.extend(
        [
            "",
            "## 5. Prioritized Evidence & Map Completion Plan",
            "",
            "1. **Tier 1 — Re-scrape Thumbnail-Only Albums & Promote High-Res Shoots:**",
            (
                "   - Re-scrape thumbnail-only (`< 512px` short-side) albums at full resolution "
                "before catalog promotion or GPU DA3 extraction."
            ),
            (
                "   - Classify missing non-act axes (`pose`, `lighting`, `expression`) "
                "when LM Studio holds GPU."
            ),
            (
                "2. **Tier 2 — Batch GPU Sidecar Extraction "
                "(`maps/depth/shoots` + `maps/pose/shoots` on Hi-Res Only):**"
            ),
            (
                f"   - {sh_out} / {shoot_total} shoot plates have CPU soft-edge outlines "
                "in `maps/outline/shoots/`."
            ),
            (
                "   - Check `python -m chromatic_router status` before running GPU "
                "DA3/DWPose extraction on hi-res albums."
            ),
            "3. **Tier 3 — Net-New Source Acquisition:**",
            (
                "   - Acquire missing visual acts, settings, and stress-test slots "
                "absent from both `catalog/` and `shoots/`."
            ),
            "",
        ]
    )

    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text("\n".join(lines), encoding="utf-8")
    return out_file


def cli_main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `ref-studio coverage`."""
    parser = argparse.ArgumentParser(
        prog="ref-studio coverage",
        description="Build COVERAGE_EVIDENCE_REPORT.md and/or profile_coverage.jsonl.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Reference library root (defaults to REFERENCE_LIBRARY_ROOT).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output path for COVERAGE_EVIDENCE_REPORT.md.",
    )
    parser.add_argument(
        "--atlas-root",
        type=Path,
        default=None,
        help="Override .01_Active_Atlas_Profiles directory.",
    )
    parser.add_argument(
        "--profiles-only",
        action="store_true",
        help="Only write profile_coverage.jsonl ledger.",
    )
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="Only write COVERAGE_EVIDENCE_REPORT.md.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit JSON summary.",
    )
    args = parser.parse_args(argv)

    root = args.root if args.root is not None else default_ref_lib_root()

    if args.profiles_only and args.report_only:
        parser.error("Cannot combine --profiles-only and --report-only")

    summary: dict[str, Any] = {}
    if not args.profiles_only:
        report_path = generate_coverage_report(root, output_path=args.out)
        summary["report_path"] = str(report_path)

    if not args.report_only:
        db_path = root / "reference_library.db"
        if db_path.is_file():
            ledger_summary = write_profile_coverage_ledger(
                root, atlas_root=args.atlas_root, db_path=db_path
            )
            summary.update(ledger_summary)

    if args.as_json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        if "report_path" in summary:
            print(f"wrote {summary['report_path']}")
        if "out" in summary:
            print(json.dumps({k: v for k, v in summary.items() if k != "report_path"}))
    return 0
