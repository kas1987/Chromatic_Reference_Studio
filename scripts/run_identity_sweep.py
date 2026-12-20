"""P1 prioritized CPU ArcFace identity sweep. Does not relabel atlas_profile."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from reference_studio.identity_check import (  # noqa: E402
    DEFAULT_MATCH_COS,
    DEFAULT_MATCH_MARGIN,
    collect_vectors,
    discover_reference_images,
    priority_sample,
    score_probe,
)
from reference_studio.library import default_ref_lib_root  # noqa: E402
from reference_studio.pornpics_taxonomy.atlas import DEFAULT_ATLAS_ROOT  # noqa: E402
from reference_studio.pornpics_taxonomy.backfill import default_pornpics_db  # noqa: E402
from reference_studio.pornpics_taxonomy.gallery import pornstar_slug_to_atlas_slug  # noqa: E402

WRITTEN_BY = "scripts.run_identity_sweep"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
DEFAULT_SAMPLE = 12


def fast_cpu_vector_fn(min_det_score: float = 0.35, max_dim: int = 1280):
    """CPU ArcFace using detection+recognition only (skips landmark/gender heads)."""
    import sys

    pipeline = Path(r"D:\.102_Chromatic_Tele\.70_NSFW_Pipeline\scripts")
    if str(pipeline) not in sys.path:
        sys.path.insert(0, str(pipeline))
    import cv2
    import numpy as np
    from insightface.app import FaceAnalysis

    app = FaceAnalysis(
        name="antelopev2",
        root=r"D:\.000_CUI\Models\insightface",
        providers=["CPUExecutionProvider"],
        allowed_modules=["detection", "recognition"],
    )
    app.prepare(ctx_id=-1, det_size=(640, 640))

    def vector(path: Path):
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if img is None or img.size == 0:
            return None
        h, w = img.shape[:2]
        if max(h, w) > max_dim:
            scale = max_dim / float(max(h, w))
            img = cv2.resize(
                img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA
            )
        faces = app.get(img)
        if not faces:
            return None
        face = max(
            faces,
            key=lambda f: float((f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1])),
        )
        if float(getattr(face, "det_score", 0.0) or 0.0) < min_det_score:
            return None
        emb = getattr(face, "embedding", None)
        if emb is None:
            return None
        vec = np.asarray(emb, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(vec))
        return vec / norm if norm > 1e-12 else None

    return vector


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _atlas_image_count(atlas_root: Path, slug: str) -> int:
    img_root = atlas_root / slug / "media" / "images"
    if not img_root.is_dir():
        return 0
    return sum(
        1
        for path in img_root.rglob("*")
        if path.is_file() and path.suffix.lower() in IMAGE_EXTS
    )


def classify_shoots(
    *,
    library_db: Path,
    pornpics_db: Path,
    atlas_root: Path,
) -> dict[str, Any]:
    lib = _ro(library_db)
    pp = _ro(pornpics_db)
    try:
        albums = {
            str(r["shoot_key"]): str(r["gallery_id"])
            for r in pp.execute("SELECT shoot_key, gallery_id FROM external_album")
        }
        perfs: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in pp.execute(
            "SELECT gallery_id, pornpics_slug, atlas_profile FROM external_album_performer"
        ):
            perfs[str(row["gallery_id"])].append(dict(row))
        plates_by_shoot: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in lib.execute(
            """
            SELECT shoot_key, plate_file, atlas_profile, sha256
            FROM shoot_plates
            WHERE shoot_key LIKE 'pornpics_%'
            ORDER BY shoot_key, plate_file
            """
        ):
            plates_by_shoot[str(row["shoot_key"])].append(dict(row))
    finally:
        lib.close()
        pp.close()

    hard: list[str] = []
    slug_absent: list[str] = []
    zero_models: list[str] = []
    multi: list[str] = []
    one_image: list[str] = []
    details: dict[str, dict[str, Any]] = {}

    for shoot_key, plates in sorted(plates_by_shoot.items()):
        gid = albums.get(shoot_key) or shoot_key.removeprefix("pornpics_")
        models = perfs.get(gid, [])
        matched = {m["atlas_profile"] for m in models if m.get("atlas_profile")}
        porn_atlas = {
            pornstar_slug_to_atlas_slug(str(m["pornpics_slug"]))
            for m in models
            if m.get("pornpics_slug")
        }
        plate_slugs = {p["atlas_profile"] for p in plates if p.get("atlas_profile")}
        atlas_linked = 0
        if shoot_key:
            atlas_linked = 1 if matched else 0
        details[shoot_key] = {
            "gallery_id": gid,
            "plate_count": len(plates),
            "plate_slugs": sorted(plate_slugs),
            "matched_atlas": sorted(matched),
            "model_count": len(models),
            "models": models,
            "atlas_linked": atlas_linked,
        }
        if len(models) == 1 and plate_slugs and matched and plate_slugs.isdisjoint(matched):
            hard.append(shoot_key)
        if plate_slugs and not plate_slugs.issubset(matched | porn_atlas):
            slug_absent.append(shoot_key)
        if len(models) == 0:
            zero_models.append(shoot_key)
        if len(models) > 1:
            multi.append(shoot_key)
        if any(_atlas_image_count(atlas_root, slug) == 1 for slug in plate_slugs):
            one_image.append(shoot_key)

    priority: list[tuple[int, str, str]] = []
    seen: set[str] = set()

    def add(bucket: int, keys: list[str], reason: str) -> None:
        for key in keys:
            if key in seen:
                continue
            seen.add(key)
            priority.append((bucket, key, reason))

    add(1, hard, "single_performer_hard_mismatch")
    add(
        1,
        [k for k in slug_absent if k not in hard and k not in zero_models],
        "plate_slug_absent_from_models",
    )
    add(2, zero_models, "zero_models")
    add(3, multi, "multi_performer_plate_level")
    add(4, one_image, "one_image_refs")

    return {
        "hard": hard,
        "slug_absent": slug_absent,
        "zero_models": zero_models,
        "multi": multi,
        "one_image": one_image,
        "priority": priority,
        "details": details,
        "plates_by_shoot": plates_by_shoot,
    }


def _ref_vectors(
    slug: str,
    *,
    atlas_root: Path,
    sample: int,
    vector_fn,
    cache: dict[str, list[Any]],
    census: dict[str, Any],
) -> list[Any]:
    if slug in cache:
        return cache[slug]
    pdir = atlas_root / slug
    if not pdir.is_dir():
        cache[slug] = []
        census[slug] = {"error": "profile_dir_missing"}
        return []
    items, tiers = discover_reference_images(pdir)
    sampled = priority_sample(items, sample)
    cache[slug] = collect_vectors(sampled, vector_fn)
    census[slug] = {
        "discovered": len(items),
        "sampled": len(sampled),
        "usable_faces": len(cache[slug]),
        "tiers": dict(sorted(tiers.items())),
        "image_count": _atlas_image_count(atlas_root, slug),
    }
    return cache[slug]


def run_sweep(
    *,
    ref_lib: Path,
    library_db: Path,
    pornpics_db: Path,
    atlas_root: Path,
    out_dir: Path,
    sample: int = DEFAULT_SAMPLE,
    limit_shoots: int = 0,
) -> dict[str, Any]:
    classified = classify_shoots(
        library_db=library_db, pornpics_db=pornpics_db, atlas_root=atlas_root
    )
    priority = classified["priority"]
    if limit_shoots > 0:
        priority = priority[:limit_shoots]

    print("loading CPU ArcFace (detection+recognition)", flush=True)
    raw_fn = fast_cpu_vector_fn()
    vec_cache: dict[str, Any] = {}

    def vector_fn(path: Path):
        key = str(Path(path).resolve()) if Path(path).exists() else str(path)
        if key not in vec_cache:
            vec_cache[key] = raw_fn(Path(path))
        return vec_cache[key]

    ref_cache: dict[str, list[Any]] = {}
    census: dict[str, Any] = {}
    shoot_reports: list[dict[str, Any]] = []

    for bucket, shoot_key, reason in priority:
        detail = classified["details"][shoot_key]
        plates = classified["plates_by_shoot"][shoot_key]
        candidates: list[str] = []
        for slug in detail["plate_slugs"]:
            if slug and slug not in candidates:
                candidates.append(slug)
        for model in detail["models"]:
            atlas = model.get("atlas_profile") or pornstar_slug_to_atlas_slug(
                str(model.get("pornpics_slug") or "")
            )
            if atlas and (atlas_root / atlas).is_dir() and atlas not in candidates:
                candidates.append(atlas)
        # Always include the two known hard-mismatch counterparts when present.
        reference_vectors = {
            slug: _ref_vectors(
                slug,
                atlas_root=atlas_root,
                sample=sample,
                vector_fn=vector_fn,
                cache=ref_cache,
                census=census,
            )
            for slug in candidates
        }
        print(
            f"start {shoot_key} bucket={bucket} plates={len(plates)} refs={candidates}",
            flush=True,
        )
        plate_rows: list[dict[str, Any]] = []
        for plate_idx, plate in enumerate(plates, start=1):
            rel = str(plate["plate_file"]).replace("\\", "/")
            path = ref_lib / rel
            vecs = collect_vectors([path], vector_fn) if path.is_file() else []
            if plate_idx == 1 or plate_idx == len(plates) or plate_idx % 5 == 0:
                print(
                    f"  plate {plate_idx}/{len(plates)} {rel} faces={len(vecs)}",
                    flush=True,
                )
            scored = score_probe(
                vecs,
                reference_vectors,
                match_cos=DEFAULT_MATCH_COS,
                match_margin=DEFAULT_MATCH_MARGIN,
            )
            top = (scored.get("top1") or {}).get("slug")
            stored = str(plate.get("atlas_profile") or "")
            plate_rows.append(
                {
                    "plate_file": rel,
                    "stored_atlas_profile": stored,
                    "present": path.is_file(),
                    "probe_faces": len(vecs),
                    "verdict": scored.get("verdict"),
                    "reason": scored.get("reason"),
                    "top1": scored.get("top1"),
                    "runner_up": scored.get("runner_up"),
                    "margin": scored.get("margin"),
                    "agrees_with_stored": bool(top and stored and top == stored),
                    "confidence": (
                        "high"
                        if scored.get("verdict") == "match" and (scored.get("margin") or 0) >= 0.12
                        else "medium"
                        if scored.get("verdict") == "match"
                        else "low"
                        if scored.get("verdict") == "no_match"
                        else "abstained"
                    ),
                    "reliable": scored.get("verdict") == "match",
                    "source": "cpu_arcface",
                }
            )
        shoot_reports.append(
            {
                "shoot_key": shoot_key,
                "priority_bucket": bucket,
                "priority_reason": reason,
                "plate_level": True,
                "candidates": candidates,
                "detail": {
                    k: detail[k]
                    for k in (
                        "gallery_id",
                        "plate_count",
                        "plate_slugs",
                        "matched_atlas",
                        "model_count",
                        "atlas_linked",
                    )
                },
                "plates": plate_rows,
            }
        )
        print(
            f"[{len(shoot_reports)}/{len(priority)}] {shoot_key} bucket={bucket} "
            f"plates={len(plate_rows)} reason={reason}",
            flush=True,
        )
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "p1_identity_sweep.partial.json").write_text(
            json.dumps(
                {
                    "written_by": WRITTEN_BY,
                    "completed_shoots": len(shoot_reports),
                    "shoots": shoot_reports,
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )

    report = {
        "schema_version": "1.0.0",
        "written_by": WRITTEN_BY,
        "source_evidence": f"{library_db} + {pornpics_db} + {atlas_root}",
        "confidence_tier": "verified_cpu",
        "supersedes_id": None,
        "generated_at_utc": _utc_now(),
        "auto_relabel": False,
        "notes": [
            "Verdicts are human-reviewable only; atlas_profile was not rewritten.",
            "lolly_hardcore is shoot-only and atlas_linked=0 on album performers.",
            "pornpics_74578686 stores riley_reyes while album models include emy-reyes / ralph_long.",
        ],
        "audit_buckets": {
            "hard": classified["hard"],
            "slug_absent": classified["slug_absent"],
            "zero_models": classified["zero_models"],
            "multi": classified["multi"],
            "one_image": classified["one_image"],
            "counts": {
                "hard": len(classified["hard"]),
                "slug_absent": len(classified["slug_absent"]),
                "zero_models": len(classified["zero_models"]),
                "multi": len(classified["multi"]),
                "one_image": len(classified["one_image"]),
            },
        },
        "references": census,
        "shoots": shoot_reports,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "p1_identity_sweep.json"
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    report["report_path"] = str(out_path)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prioritized CPU ArcFace identity sweep.")
    parser.add_argument("--ref-lib", type=Path, default=None)
    parser.add_argument("--library-db", type=Path, default=None)
    parser.add_argument("--pornpics-db", type=Path, default=None)
    parser.add_argument("--atlas-root", type=Path, default=DEFAULT_ATLAS_ROOT)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=ROOT / "reports" / "2026-12-19-quality-identity-tags",
    )
    parser.add_argument("--sample", type=int, default=DEFAULT_SAMPLE)
    parser.add_argument("--limit-shoots", type=int, default=0)
    parser.add_argument("--classify-only", action="store_true")
    args = parser.parse_args(argv)
    ref_lib = args.ref_lib if args.ref_lib is not None else default_ref_lib_root()
    library_db = args.library_db or (ref_lib / "reference_library.db")
    pornpics_db = args.pornpics_db if args.pornpics_db is not None else default_pornpics_db()
    if args.classify_only:
        classified = classify_shoots(
            library_db=library_db, pornpics_db=pornpics_db, atlas_root=args.atlas_root
        )
        summary = {
            "hard": classified["hard"],
            "slug_absent_count": len(classified["slug_absent"]),
            "zero_models": classified["zero_models"],
            "multi_count": len(classified["multi"]),
            "one_image_count": len(classified["one_image"]),
            "priority_count": len(classified["priority"]),
        }
        print(json.dumps(summary, indent=2))
        return 0
    report = run_sweep(
        ref_lib=ref_lib,
        library_db=library_db,
        pornpics_db=pornpics_db,
        atlas_root=args.atlas_root,
        out_dir=args.out_dir,
        sample=args.sample,
        limit_shoots=args.limit_shoots,
    )
    print(f"wrote {report['report_path']} shoots={len(report['shoots'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
