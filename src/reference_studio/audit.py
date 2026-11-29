"""CPU-first metadata, Atlas-linkage, coverage, overkill, and multi-use discovery audit."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .library import ReferenceLibrary, default_ref_lib_root

CANONICAL_ACT_GROUPS: tuple[str, ...] = (
    "one_site_penetration",
    "multi_insertion",
    "oral",
    "fluid_result",
    "hands_and_feet",
    "body_only",
)

_ACT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "one_site_penetration": (
        "one_site_penetration",
        "vaginal_penetration",
        "anal_penetration",
        "vaginal_toy_penetration",
        "anal_toy_penetration",
        "doggystyle",
        "doggy",
        "missionary",
        "cowgirl",
        "vaginal sex",
        "anal sex",
        "couch fuck",
        "solid fuck",
        "hardcore fuck",
        "pov fuck",
        "fucked by",
    ),
    "multi_insertion": (
        "multi_insertion",
        "double_penetration",
        "double_vaginal",
        "double_anal",
        "triple_penetration",
        "threesome",
        "gangbang",
        "airtight",
        "dp",
        "dap",
        "tp",
    ),
    "oral": (
        "oral_penetration",
        "oral_ingestion_semen",
        "semen_exchange_oral",
        "ass_to_mouth",
        "cunnilingus",
        "blowbang",
        "blowjob",
        "deepthroat",
        "cum_swap",
        "swaps cum",
        "swallowing",
        "rimjob",
        "oral",
    ),
    "fluid_result": (
        "fluid_result",
        "ejaculation",
        "facial",
        "cumshot",
        "bukkake",
        "creampie",
        "covered in cum",
        "swaps cum",
        "swallowing",
        "squirting",
        "real_excessive",
    ),
    "hands_and_feet": (
        "hands_and_feet",
        "hand_stimulation",
        "handjob",
        "footjob",
        "fingering",
    ),
    "body_only": (
        "body_only",
        "solo",
        "posing in a thong",
        "gets naked",
        "wearing heels",
        "striptease",
        "glamour",
        "lingerie",
    ),
}


def _norm_key(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def _pretty_slug(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").lower()).strip("_")


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone()
    return row is not None


def _resolve_atlas_root(explicit_root: str | Path | None = None) -> Path | None:
    if explicit_root is not None and str(explicit_root).strip():
        cand = Path(str(explicit_root).strip())
        return cand if cand.is_dir() else None
    for env_key in ("CHROMATIC_ATLAS_PROFILES_ROOT", "ATLAS_PROFILES_ROOT"):
        env_val = os.environ.get(env_key, "").strip()
        if env_val:
            cand = Path(env_val)
            return cand if cand.is_dir() else None
    anchor = Path(__file__).resolve().anchor or "D:\\"
    cand = Path(anchor) / ".101_Persona_Metadata_Atlas" / ".01_Active_Atlas_Profiles"
    return cand if cand.is_dir() else None


def _has_nonempty_lane_review(entry: Path) -> bool:
    lr = entry / "media" / "images" / "lane_review"
    if not lr.is_dir():
        return False
    try:
        return next(lr.iterdir(), None) is not None
    except OSError:
        return False


def _load_default_atlas_profiles(atlas_root: Path | None = None) -> list[tuple[str, str]]:
    root = atlas_root if (atlas_root is not None and atlas_root.is_dir()) else _resolve_atlas_root()
    if root is None:
        return []
    profiles: list[tuple[str, str]] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        if not _has_nonempty_lane_review(entry):
            continue
        char_name = entry.name.replace("_", " ").title()
        prof_file = entry / "metadata" / "profile" / "CHARACTER_PROFILE.json"
        if prof_file.is_file():
            try:
                raw = json.loads(prof_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    raw_name = re.sub(r"\s+", " ", str(raw.get("character_name") or "")).strip()
                    if raw_name:
                        char_name = raw_name
            except (OSError, json.JSONDecodeError):
                pass
        profiles.append((entry.name, char_name))
    return profiles


def _load_default_lora_entries(loras_root: Path | None = None) -> list[tuple[str, str]]:
    root = loras_root
    if root is None:
        anchor = Path(__file__).resolve().anchor or "D:\\"
        cand = Path(anchor) / ".000_AI" / "Models" / "loras"
        if cand.is_dir():
            root = cand
    if root is None or not root.is_dir():
        return []

    entries: list[tuple[str, str]] = []
    rly_root = root / "Krea2" / "characters" / "RLY_Thot"
    if rly_root.is_dir():
        for folder in sorted(
            (p for p in rly_root.iterdir() if p.is_dir()), key=lambda p: p.name.lower()
        ):
            weights = sorted(folder.glob("*.safetensors"))
            if not weights:
                continue
            weight = max(weights, key=lambda p: p.stat().st_size)
            lora_name = f"Krea2\\characters\\RLY_Thot\\{folder.name}\\{weight.name}"
            entries.append((folder.name, lora_name))

    krea_root = root / "Krea2"
    if krea_root.is_dir():
        for fp in sorted(krea_root.rglob("*.safetensors")):
            if not fp.is_file():
                continue
            rel = str(fp.relative_to(root)).replace("/", "\\")
            parts = [part.strip().lower() for part in rel.split("\\") if part]
            if any(p in {"characters", "character", "rly_thot", "archetype"} for p in parts):
                stem = fp.stem
                if stem:
                    entries.append((stem, rel))
    return entries


def _load_scrape_metas(ref_lib: Path) -> dict[str, dict[str, Any]]:
    metas: dict[str, dict[str, Any]] = {}
    shoots_dir = ref_lib / "shoots"
    if not shoots_dir.is_dir():
        return metas
    for meta_path in shoots_dir.glob("*/scrape_meta.json"):
        shoot_key = meta_path.parent.name
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            metas[shoot_key] = data
    return metas


def _extract_secondary_acts(text_blobs: Sequence[str], primary_act: str) -> list[str]:
    joined = " ".join(str(b or "").lower() for b in text_blobs)
    hits: list[str] = []
    for act, keywords in _ACT_KEYWORDS.items():
        if act == primary_act:
            continue
        matched = False
        for kw in keywords:
            if len(kw) <= 3:
                if re.search(rf"\b{re.escape(kw)}\b", joined):
                    matched = True
                    break
            elif kw in joined:
                matched = True
                break
        if matched:
            hits.append(act)
    return sorted(hits)


def _resolve_profile(
    *,
    raw_profile: str,
    text_blob: str,
    atlas_map: dict[str, str],
    lora_map: dict[str, str],
) -> tuple[str, str, bool, bool]:
    """Return (resolved_profile, atlas_slug, atlas_linked, lora_linked)."""
    norm_raw = _norm_key(raw_profile)
    if norm_raw:
        atlas_slug = atlas_map.get(norm_raw, "")
        lora_hit = norm_raw in lora_map
        return (_pretty_slug(raw_profile), atlas_slug, bool(atlas_slug), lora_hit)

    norm_blob = _norm_key(text_blob)
    for key, slug in atlas_map.items():
        if len(key) >= 6 and key in norm_blob:
            return (slug, slug, True, key in lora_map)
    for key in lora_map:
        if len(key) >= 6 and key in norm_blob:
            return (_pretty_slug(key), "", False, True)
    return ("", "", False, False)


def _classify_act_verdict(
    *,
    unique_count: int,
    depth_pct: float,
    top_share_pct: float,
) -> str:
    if unique_count < 80:
        return "SHORT"
    if depth_pct < 40.0:
        return "DEPTH_SHORT"
    if unique_count >= 150 and top_share_pct > 35.0:
        return "SKEWED"
    if unique_count > 750:
        return "OVERKILL"
    return "HEALTHY"


def _format_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines: list[str] = [
        "# Reference Library Metadata, Atlas Linkage & Coverage Audit",
        "",
        f"- **Generated (CPU-only):** `{report['generated_at']}`",
        f"- **Database:** `{report['db_path']}`",
        (
            f"- **Total raw indexed rows:** `{s['total_rows']}` "
            f"(`{s['unique_sha_count']}` unique SHA-256)"
        ),
        f"- **Atlas Catalog profiles known:** `{s['atlas_profile_count']}` | "
        f"**Plates linked to Atlas:** `{s['atlas_linked_sha']}` ({s['atlas_linked_pct']:.1f}%)",
        f"- **Plates linked to Krea-2 Character LoRA:** `{s['lora_linked_sha']}`",
        f"- **Unlinked performer plates (named, not in Atlas):** `{s['unlinked_performer_sha']}`",
        f"- **Unattributed plates (no performer field/title match):** `{s['unattributed_sha']}`",
        f"- **Multi-use upside plates (secondary act != primary act):** `{s['multi_use_sha']}`",
        f"- **User Depth-Tagged (`plate_depth_tags`):** `{s['depth_tagged_count']}`",
        "",
        "---",
        "",
        "## 1. Act Coverage, Depth Readiness & Overkill / Shortage Matrix",
        "",
        "| Primary `act_group` | Unique SHA | DA3 Depth (%) | User Tagged | Top Profile Share | "
        "Multi-Use Upside | Verdict |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for row in report["act_coverage"]:
        lines.append(
            f"| `{row['act_group']}` | {row['unique_sha']} | "
            f"{row['depth_count']} ({row['depth_pct']:.1f}%) | {row['user_tagged']} | "
            f"`{row['top_profile'] or '-'}` ({row['top_share_pct']:.1f}%) | "
            f"{row['multi_use_count']} | **{row['verdict']}** |"
        )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 2. Multi-Use Potential (Tagged-For vs Discovered Secondary Act Signals)",
            "",
            "| Primary -> Discovered Secondary Act | Unique Plates | Depth-Ready | Sample Shoots |",
            "|---|---:|---:|---|",
        ]
    )
    for pair in report["multi_use_matrix"][:20]:
        samples = ", ".join(f"`{k}`" for k in pair["sample_shoots"][:3]) or "-"
        lines.append(
            f"| `{pair['primary']}` -> `{pair['secondary']}` | {pair['count']} | "
            f"{pair['depth_count']} | {samples} |"
        )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 3. Top Profiles / Performers (Atlas Link, Volume & Concentration Risk)",
            "",
            "| Profile / Performer | Unique SHA | Atlas Linked | LoRA Linked | Primary Acts | "
            "Flag |",
            "|---|---:|:---:|:---:|---|---|",
        ]
    )
    for prof in report["top_profiles"][:25]:
        acts_str = ", ".join(f"{a}:{n}" for a, n in prof["acts"][:3])
        atlas_cell = f"`{prof['atlas_slug']}`" if prof["atlas_linked"] else "No"
        lora_cell = "Yes" if prof["lora_linked"] else "No"
        if prof["unique_sha"] > 250:
            flag = "**OVERKILL**"
        elif prof["unique_sha"] > 120:
            flag = "SKEW_RISK"
        else:
            flag = "OK"
        lines.append(
            f"| `{prof['profile']}` | {prof['unique_sha']} | {atlas_cell} | "
            f"{lora_cell} | {acts_str} | {flag} |"
        )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 4. Known Atlas Profiles Presence Check",
            "",
            "| Atlas Slug | Linked Plates | Status |",
            "|---|---:|---|",
        ]
    )
    for ap in report["atlas_profiles"]:
        status = "Active coverage" if ap["unique_sha"] > 0 else "**0 plates in reference library**"
        lines.append(f"| `{ap['slug']}` | {ap['unique_sha']} | {status} |")

    lines.extend(
        [
            "",
            "---",
            "",
            "## 5. Deterministic CPU -> GPU Next Queue",
            "",
            "1. **Run GPU DA3 + DWPose backfill on `DEPTH_SHORT` buckets first** "
            "(especially `one_site_penetration` & `body_only` missing depth) before new scrapes.",
            "2. **Stratify/balance `SKEW_RISK` (>120) or `OVERKILL` (>250) performers when "
            "sampling** (high volume only needs per-profile caps, not deletion).",
            "3. **Review `multi_use_candidates` via VLM (GPU turn) or Bulk Tagger** — plates in "
            "`fluid_result` / `body_only` with `one_site_penetration` or `oral` cues are ready "
            "for dual-act tagging without downloading any new media.",
        ]
    )
    return "\n".join(lines) + "\n"


def run_metadata_atlas_audit(
    *,
    ref_lib_root: Path | None = None,
    db_path: Path | None = None,
    atlas_root: Path | None = None,
    atlas_profiles: Sequence[tuple[str, str]] | None = None,
    lora_entries: Sequence[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Run CPU-only metadata, Atlas linkage, coverage, and multi-use discovery audit."""
    lib = ReferenceLibrary(ref_lib_root=ref_lib_root, db_path=db_path)
    resolved_ref = lib.ref_lib_root
    resolved_db = lib.db_path

    atlas_list = (
        list(atlas_profiles)
        if atlas_profiles is not None
        else _load_default_atlas_profiles(atlas_root)
    )
    lora_list = list(lora_entries) if lora_entries is not None else _load_default_lora_entries()

    atlas_map: dict[str, str] = {}
    for slug, char_name in atlas_list:
        if _norm_key(slug):
            atlas_map[_norm_key(slug)] = slug
        if _norm_key(char_name):
            atlas_map[_norm_key(char_name)] = slug

    lora_map: dict[str, str] = {}
    for name, lname in lora_list:
        if _norm_key(name):
            lora_map[_norm_key(name)] = lname

    scrape_metas = _load_scrape_metas(resolved_ref)
    now_iso = datetime.now(UTC).isoformat()

    with lib.connect() as conn:
        lib.ensure_schema(conn)

        shoots_meta: dict[str, dict[str, Any]] = {}
        if _table_exists(conn, "shoots"):
            for r in conn.execute("SELECT * FROM shoots"):
                shoots_meta[str(r["shoot_key"])] = dict(r)

        depth_tagged_ids: set[str] = set()
        if _table_exists(conn, "plate_depth_tags"):
            depth_tagged_ids = {
                str(r["plate_id"]) for r in conn.execute("SELECT plate_id FROM plate_depth_tags")
            }

        raw_records: list[dict[str, Any]] = []
        if _table_exists(conn, "shoot_plates"):
            for r in conn.execute("SELECT * FROM shoot_plates"):
                rec = dict(r)
                rec["_source_table"] = "shoot_plates"
                raw_records.append(rec)
        if _table_exists(conn, "plates"):
            for r in conn.execute("SELECT * FROM plates"):
                rec = dict(r)
                rec["_source_table"] = "plates"
                raw_records.append(rec)

        audit_rows: list[tuple[Any, ...]] = []
        unique_by_sha: dict[str, dict[str, Any]] = {}

        for rec in raw_records:
            plate_id = str(rec["id"])
            source_table = rec["_source_table"]
            sha = str(rec.get("sha256") or "").strip() or f"id:{plate_id}"
            shoot_key = str(rec.get("shoot_key") or "").strip()
            primary_act = str(rec.get("act_group") or "uncategorized").strip() or "uncategorized"
            has_depth = 1 if str(rec.get("depth_file") or "").strip() else 0

            shoot_row = shoots_meta.get(shoot_key, {})
            disk_meta = scrape_metas.get(shoot_key, {})
            raw_profile = str(
                rec.get("atlas_profile")
                or rec.get("source_profile")
                or disk_meta.get("atlas_profile")
                or disk_meta.get("performer")
                or ""
            ).strip()

            text_blobs = [
                str(shoot_row.get("title") or ""),
                str(shoot_row.get("notes") or ""),
                str(shoot_row.get("lanes_json") or ""),
                str(disk_meta.get("title") or ""),
                json.dumps(disk_meta.get("lanes", "")),
                str(rec.get("visual_act") or ""),
                str(rec.get("tags_json") or ""),
                str(rec.get("axes_json") or ""),
                str(rec.get("prompt_fragment") or ""),
            ]
            resolved_prof, atlas_slug, atlas_linked, lora_linked = _resolve_profile(
                raw_profile=raw_profile,
                text_blob=" ".join(text_blobs[:4]),
                atlas_map=atlas_map,
                lora_map=lora_map,
            )
            secondary = _extract_secondary_acts(text_blobs, primary_act)
            is_multi = 1 if secondary else 0

            audit_rows.append(
                (
                    plate_id,
                    source_table,
                    sha,
                    resolved_prof,
                    atlas_slug,
                    1 if atlas_linked else 0,
                    1 if lora_linked else 0,
                    primary_act,
                    json.dumps(secondary),
                    is_multi,
                    has_depth,
                    now_iso,
                )
            )

            if sha not in unique_by_sha or (
                unique_by_sha[sha]["source_table"] != "shoot_plates"
                and source_table == "shoot_plates"
            ):
                unique_by_sha[sha] = {
                    "plate_id": plate_id,
                    "source_table": source_table,
                    "sha256": sha,
                    "shoot_key": shoot_key,
                    "resolved_profile": resolved_prof,
                    "atlas_slug": atlas_slug,
                    "atlas_linked": atlas_linked,
                    "lora_linked": lora_linked,
                    "primary_act": primary_act,
                    "secondary_acts": secondary,
                    "is_multi_use": bool(secondary),
                    "has_depth": bool(has_depth),
                    "user_tagged": plate_id in depth_tagged_ids,
                }

        active_ids = {str(r["id"]) for r in raw_records}
        existing_non_arch = conn.execute(
            "SELECT plate_id FROM plate_metadata_audit "
            "WHERE COALESCE(cpu_triage_flag, 'keep') NOT LIKE 'archived_%'"
        ).fetchall()
        stale_ids = [
            (str(r["plate_id"]),) for r in existing_non_arch if str(r["plate_id"]) not in active_ids
        ]
        if stale_ids:
            conn.executemany("DELETE FROM plate_metadata_audit WHERE plate_id = ?", stale_ids)

        conn.executemany(
            """
            INSERT INTO plate_metadata_audit (
                plate_id, source_table, sha256, resolved_profile, atlas_slug,
                atlas_linked, lora_linked, primary_act_group, secondary_acts_json,
                is_multi_use, has_depth, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(plate_id) DO UPDATE SET
                resolved_profile = excluded.resolved_profile,
                atlas_slug = excluded.atlas_slug,
                atlas_linked = excluded.atlas_linked,
                lora_linked = excluded.lora_linked,
                primary_act_group = excluded.primary_act_group,
                secondary_acts_json = excluded.secondary_acts_json,
                is_multi_use = excluded.is_multi_use,
                has_depth = excluded.has_depth,
                updated_at = excluded.updated_at
            """,
            audit_rows,
        )
        conn.commit()

    items = list(unique_by_sha.values())
    total_sha = len(items)

    by_act: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_profile: dict[str, list[dict[str, Any]]] = defaultdict(list)
    multi_pairs: dict[tuple[str, str], dict[str, Any]] = {}
    atlas_counts: Counter[str] = Counter()

    for it in items:
        by_act[it["primary_act"]].append(it)
        if it["resolved_profile"]:
            by_profile[it["resolved_profile"]].append(it)
        if it["atlas_linked"] and it["atlas_slug"]:
            atlas_counts[it["atlas_slug"]] += 1
        for sec in it["secondary_acts"]:
            key = (it["primary_act"], sec)
            bucket = multi_pairs.setdefault(
                key,
                {
                    "primary": key[0],
                    "secondary": key[1],
                    "count": 0,
                    "depth_count": 0,
                    "shoots": set(),
                },
            )
            bucket["count"] += 1
            if it["has_depth"]:
                bucket["depth_count"] += 1
            if it["shoot_key"]:
                bucket["shoots"].add(it["shoot_key"])

    act_coverage: list[dict[str, Any]] = []
    for act, group in sorted(by_act.items(), key=lambda kv: -len(kv[1])):
        n = len(group)
        depth_n = sum(1 for g in group if g["has_depth"])
        tagged_n = sum(1 for g in group if g["user_tagged"])
        multi_n = sum(1 for g in group if g["is_multi_use"])
        prof_counts = Counter(g["resolved_profile"] for g in group if g["resolved_profile"])
        top_prof, top_cnt = prof_counts.most_common(1)[0] if prof_counts else ("", 0)
        top_share = (top_cnt / n * 100.0) if n else 0.0
        depth_pct = (depth_n / n * 100.0) if n else 0.0
        act_coverage.append(
            {
                "act_group": act,
                "unique_sha": n,
                "depth_count": depth_n,
                "depth_pct": round(depth_pct, 1),
                "user_tagged": tagged_n,
                "multi_use_count": multi_n,
                "top_profile": top_prof,
                "top_share_pct": round(top_share, 1),
                "verdict": _classify_act_verdict(
                    unique_count=n, depth_pct=depth_pct, top_share_pct=top_share
                ),
            }
        )

    top_profiles: list[dict[str, Any]] = []
    for prof, group in sorted(by_profile.items(), key=lambda kv: -len(kv[1])):
        acts_c = Counter(g["primary_act"] for g in group)
        atlas_slug = next((g["atlas_slug"] for g in group if g["atlas_slug"]), "")
        top_profiles.append(
            {
                "profile": prof,
                "unique_sha": len(group),
                "atlas_linked": any(g["atlas_linked"] for g in group),
                "atlas_slug": atlas_slug,
                "lora_linked": any(g["lora_linked"] for g in group),
                "acts": acts_c.most_common(),
            }
        )

    multi_use_matrix = [
        {
            "primary": v["primary"],
            "secondary": v["secondary"],
            "count": v["count"],
            "depth_count": v["depth_count"],
            "sample_shoots": sorted(v["shoots"])[:5],
        }
        for v in sorted(multi_pairs.values(), key=lambda x: -x["count"])
    ]

    atlas_linked_sha = sum(1 for it in items if it["atlas_linked"])
    lora_linked_sha = sum(1 for it in items if it["lora_linked"])
    unlinked_prof_sha = sum(1 for it in items if it["resolved_profile"] and not it["atlas_linked"])
    unattributed_sha = sum(1 for it in items if not it["resolved_profile"])
    multi_use_sha = sum(1 for it in items if it["is_multi_use"])

    report: dict[str, Any] = {
        "schema_version": "1.0.0",
        "written_by": "reference_studio.audit",
        "source_evidence": str(resolved_db),
        "confidence_tier": "verified_cpu",
        "supersedes_id": None,
        "generated_at": now_iso,
        "db_path": str(resolved_db),
        "summary": {
            "total_rows": len(raw_records),
            "unique_sha_count": total_sha,
            "atlas_profile_count": len({slug for slug, _ in atlas_list}),
            "atlas_linked_sha": atlas_linked_sha,
            "atlas_linked_pct": round(
                (atlas_linked_sha / total_sha * 100.0) if total_sha else 0.0, 1
            ),
            "lora_linked_sha": lora_linked_sha,
            "unlinked_performer_sha": unlinked_prof_sha,
            "unattributed_sha": unattributed_sha,
            "multi_use_sha": multi_use_sha,
            "depth_tagged_count": len(depth_tagged_ids),
        },
        "act_coverage": act_coverage,
        "multi_use_matrix": multi_use_matrix,
        "top_profiles": top_profiles,
        "atlas_profiles": [
            {"slug": slug, "unique_sha": int(atlas_counts.get(slug, 0))}
            for slug in sorted({s for s, _ in atlas_list})
        ],
    }

    resolved_ref.mkdir(parents=True, exist_ok=True)
    md_path = resolved_ref / "METADATA_ATLAS_COVERAGE_AUDIT.md"
    json_path = resolved_ref / "metadata_atlas_audit.json"
    md_path.write_text(_format_markdown(report), encoding="utf-8")
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    report["markdown_path"] = str(md_path)
    report["json_path"] = str(json_path)
    return report


def cli_main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `ref-studio audit`."""
    parser = argparse.ArgumentParser(
        prog="ref-studio audit",
        description="Run CPU-first metadata, Atlas linkage, and coverage audit.",
    )
    parser.add_argument(
        "--ref-lib",
        "--root",
        dest="ref_lib",
        type=Path,
        default=None,
        help="Reference library root (defaults to REFERENCE_LIBRARY_ROOT).",
    )
    parser.add_argument("--db", type=Path, default=None, help="Override reference_library.db path.")
    parser.add_argument(
        "--atlas-root",
        type=Path,
        default=None,
        help="Override .01_Active_Atlas_Profiles directory.",
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON report.")
    args = parser.parse_args(argv)

    ref_lib = args.ref_lib if args.ref_lib is not None else default_ref_lib_root()
    rep = run_metadata_atlas_audit(
        ref_lib_root=ref_lib,
        db_path=args.db,
        atlas_root=args.atlas_root,
    )
    if args.as_json:
        print(json.dumps(rep, indent=2))
    else:
        s = rep["summary"]
        print(
            f"[OK] Audited {s['total_rows']} rows ({s['unique_sha_count']} unique SHA): "
            f"atlas_linked={s['atlas_linked_sha']} ({s['atlas_linked_pct']}%), "
            f"multi_use={s['multi_use_sha']}, report={rep['markdown_path']}"
        )
    return 0
