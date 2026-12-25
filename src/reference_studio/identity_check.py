"""Identity isolation for pre-ingest galleries (CPU, face_grade embedder).

Answers "which Atlas profile is this gallery" as a *ranking* with an explicit
margin, instead of a single yes/no against one slug.

Two rules this module exists to enforce:

1. **Discover by provenance tier, not by stage name.** 2072/2871 Atlas profiles
   (72%) have no ``media/images/stages/`` directory at all - their stills live in
   ``media/images/sources/``. Any stage-name whitelist silently returns zero
   references for them and reports a false ``no_atlas_images``.

2. **Undecidable is not an error.** A slug with no usable reference faces yields
   ``verdict="undecidable"`` (exit 2). Only a real scoring failure exits 1/3.
   A previous ad-hoc verifier exited 1 on "no reference images", which made a
   data gap indistinguishable from a crash.

Scoring uses cosine similarity on L2-normalised ArcFace vectors.

Usage:
    ref-studio identity-check --probe <dir> --ref-slug lolly_gartner --ref-slug kira_queen
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from .path_guard import safe_child, safe_output_path
from .profile_filing import IMAGE_EXTS, _atomic_write_json

WRITTEN_BY = "reference_studio.identity_check"

# Shared InsightFace/face_grade stack; imported lazily by cpu_vector_fn().
PIPELINE_SCRIPTS = (
    Path(Path(__file__).resolve().anchor) / ".102_Chromatic_Tele" / ".70_NSFW_Pipeline" / "scripts"
)

# Provenance tiers, best first. Anything matching EXCLUDE_STAGE_TOKENS is skipped:
# a reject pile must never anchor an identity.
STAGE_TIERS: tuple[tuple[str, str], ...] = (
    ("21_solo_pass", "stage_solo_pass"),
    ("10_dup_clean", "stage_dup_clean"),
    ("55_User_Reviewed", "stage_user_reviewed"),
    ("40_VLM tagged", "stage_vlm_tagged"),
    ("00_inbox", "stage_inbox"),
    ("20_solo_queue", "stage_solo_queue"),
    ("22_multi_hold", "stage_multi_hold"),
)
SOURCE_TIERS: tuple[tuple[str, str], ...] = (
    ("sources/user_uploads", "source_user_uploads"),
    ("sources/pornpics", "source_pornpics"),
    ("collections/char_lora/face_lock", "collection_face_lock"),
)
EXCLUDE_STAGE_TOKENS: tuple[str, ...] = ("reject", "discard", "trash", "_tmp")

# Human-curated identity lock. Unlike the bulk tiers this one is small and deliberate,
# so it is never thinned by sampling: a lock that gets sampled away does not lock.
LOCK_TIER = "collection_face_lock"

DEFAULT_SAMPLE = 24
DEFAULT_MATCH_COS = 0.45
DEFAULT_MATCH_MARGIN = 0.08

VectorFn = Callable[[Path], Any]


def _is_stage_excluded(name: str) -> bool:
    low = name.casefold()
    return any(token in low for token in EXCLUDE_STAGE_TOKENS)


def discover_reference_images(profile_dir: Path) -> tuple[list[tuple[Path, str]], dict[str, int]]:
    """Return ``(path, tier)`` best-tier-first plus a per-tier count census."""
    img_root = safe_output_path(Path(profile_dir), "media/images")
    found: list[tuple[Path, str]] = []
    census: dict[str, int] = {}
    seen: set[str] = set()

    def add(path: Path, tier: str) -> None:
        rel = path.relative_to(img_root)
        if any(_is_stage_excluded(part) for part in rel.parts[:-1]):
            return
        try:
            key = os.path.normcase(str(safe_output_path(img_root, rel.as_posix())))
        except OSError:
            return
        if key in seen:
            return
        seen.add(key)
        found.append((path, tier))
        census[tier] = census.get(tier, 0) + 1

    stages_root = img_root / "stages"
    if stages_root.is_dir():
        known = dict(STAGE_TIERS)
        order = {name: i for i, name in enumerate(known)}
        stages = (p for p in stages_root.iterdir() if p.is_dir())
        for stage in sorted(stages, key=lambda p: (order.get(p.name, len(order)), p.name)):
            if _is_stage_excluded(stage.name):
                continue
            tier = known.get(stage.name, f"stage_{stage.name}")
            for path in sorted(stage.rglob("*")):
                if path.is_file() and path.suffix.lower() in IMAGE_EXTS:
                    add(path, tier)

    for rel, tier in SOURCE_TIERS:
        base = img_root / rel
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file() and path.suffix.lower() in IMAGE_EXTS:
                add(path, tier)

    # Never report zero when stills exist under an unanticipated layout.
    if not found and img_root.is_dir():
        for path in sorted(img_root.rglob("*")):
            if path.is_file() and path.suffix.lower() in IMAGE_EXTS:
                add(path, "fallback_any_image")

    return found, census


def stratified_sample(items: Sequence[Any], limit: int) -> list[Any]:
    """Evenly spaced subsample in gallery order (deterministic, no RNG)."""
    seq = list(items)
    if limit <= 0 or len(seq) <= limit:
        return seq
    step = len(seq) / float(limit)
    return [seq[int(i * step)] for i in range(limit)]


def priority_sample(items: Sequence[tuple[Path, str]], limit: int) -> list[Path]:
    """Keep the curated lock whole, then fill the budget from the remaining tiers.

    Even-spaced sampling over a large gallery silently drops a small trailing tier,
    because the lock's indices never land on a sample point. Profiles without a lock
    tier reduce exactly to ``stratified_sample`` on the unfiltered list.
    """
    locked = [p for p, tier in items if tier == LOCK_TIER]
    rest = [p for p, tier in items if tier != LOCK_TIER]
    if limit <= 0:
        return locked + rest
    if len(locked) >= limit:
        return locked[:limit]
    return locked + stratified_sample(rest, limit - len(locked))


def _unit_vectors(vectors: Iterable[Any]) -> list[Any]:
    import numpy as np

    result = []
    for raw in vectors:
        vector = np.asarray(raw, dtype=np.float64).reshape(-1)
        norm = float(np.linalg.norm(vector))
        if np.isfinite(norm) and norm > 1e-12:
            result.append(vector / norm)
    return result


def anchor_of(vectors: Iterable[Any]) -> Any:
    """L2-normalised mean of L2-normalised vectors, or None when empty."""
    import numpy as np

    vecs = _unit_vectors(vectors)
    if not vecs:
        return None
    mean = np.mean(np.stack(vecs, axis=0), axis=0)
    norm = float(np.linalg.norm(mean))
    if norm <= 1e-12:
        return None
    return mean / norm


def score_probe(
    probe_vecs: Sequence[Any],
    reference_vectors: dict[str, Sequence[Any]],
    *,
    match_cos: float = DEFAULT_MATCH_COS,
    match_margin: float = DEFAULT_MATCH_MARGIN,
) -> dict[str, Any]:
    """Rank a probe against references. Pure numpy; no model needed for tests."""
    import numpy as np

    if not -1 <= match_cos <= 1 or not 0 <= match_margin <= 2:
        raise ValueError("Invalid cosine threshold or margin")
    probe_vecs = _unit_vectors(probe_vecs)
    probe_anchor = anchor_of(probe_vecs)
    ranking: list[dict[str, Any]] = []
    if probe_anchor is None:
        return {"verdict": "undecidable", "reason": "no probe face vectors", "ranking": []}

    for slug, vecs in reference_vectors.items():
        vecs = _unit_vectors(vecs)
        ref_anchor = anchor_of(vecs)
        if ref_anchor is None:
            ranking.append({"slug": slug, "status": "no_usable_reference", "scored_faces": 0})
            continue
        scores = np.clip(np.stack(probe_vecs) @ ref_anchor, -1.0, 1.0)
        ranking.append(
            {
                "slug": slug,
                "status": "scored",
                "scored_faces": len(vecs),
                "anchor_cos": float(scores.mean()),
                "med_cos": round(float(np.median(scores)), 4),
                "min_cos": round(float(scores.min()), 4),
                "max_cos": round(float(scores.max()), 4),
                "probe_anchor_cos": round(float(np.dot(probe_anchor, ref_anchor)), 4),
                "pass_rate": round(float((scores >= match_cos).mean()), 3),
            }
        )

    scored = [row for row in ranking if row["status"] == "scored"]
    scored.sort(key=lambda row: row["anchor_cos"], reverse=True)
    ranking = scored + [row for row in ranking if row["status"] != "scored"]

    if not scored:
        return {
            "verdict": "undecidable",
            "reason": "no reference slug had usable faces",
            "ranking": ranking,
        }

    top = scored[0]
    runner = scored[1] if len(scored) > 1 else None
    margin = top["anchor_cos"] - runner["anchor_cos"] if runner else None

    if top["anchor_cos"] < match_cos:
        verdict, reason = "no_match", f"top anchor_cos {top['anchor_cos']} < {match_cos}"
    elif runner is not None and (margin or 0.0) < match_margin:
        verdict, reason = (
            "undecidable",
            f"top-2 margin {margin} < {match_margin} ({top['slug']} vs {runner['slug']})",
        )
    else:
        verdict, reason = "match", None

    return {
        "verdict": verdict,
        "reason": reason,
        "top1": {"slug": top["slug"], "anchor_cos": top["anchor_cos"]},
        "runner_up": (
            {"slug": runner["slug"], "anchor_cos": runner["anchor_cos"]} if runner else None
        ),
        "margin": margin,
        "ranking": ranking,
    }


def cpu_vector_fn(min_det_score: float | None = 0.35, max_dim: int = 1600) -> VectorFn:
    """Real CPU antelopev2 vector fn, imported lazily so tests stay model-free."""
    if str(PIPELINE_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(PIPELINE_SCRIPTS))

    import cv2
    import numpy as np
    from face_grade import FrameGradePolicy, InsightFaceEmbedder

    embedder = InsightFaceEmbedder.from_policy(FrameGradePolicy.cpu_taxonomy())

    def vector(path: Path):
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if img is None or img.size == 0:
            return None
        h, w = img.shape[:2]
        if max(h, w) > max_dim:
            scale = max_dim / float(max(h, w))
            img = cv2.resize(
                img, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA
            )
        faces = embedder.app.get(img)
        if not faces:
            return None
        face = max(
            faces,
            key=lambda f: float((f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1])),
        )
        if min_det_score is not None:
            if float(getattr(face, "det_score", 0.0) or 0.0) < min_det_score:
                return None
        emb = getattr(face, "embedding", None)
        if emb is None:
            return None
        vec = np.asarray(emb, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(vec))
        return vec / norm if norm > 1e-12 else None

    return vector


def collect_vectors(paths: Sequence[Path], vector_fn: VectorFn) -> list[Any]:
    """Embed each path, dropping files that produced no usable face."""
    out: list[Any] = []
    for path in paths:
        vec = vector_fn(Path(path))
        if vec is not None:
            out.append(vec)
    return out


def run_identity_check(
    *,
    probe_dirs: Sequence[Path],
    ref_slugs: Sequence[str],
    atlas_root: Path | None = None,
    sample: int = DEFAULT_SAMPLE,
    match_cos: float = DEFAULT_MATCH_COS,
    match_margin: float = DEFAULT_MATCH_MARGIN,
    vector_fn: VectorFn | None = None,
    out_path: Path | None = None,
) -> dict[str, Any]:
    """Rank each probe gallery against every reference slug.

    ``vector_fn`` maps a path to a unit vector or None. Tests inject a stub; the
    CLI leaves it None and builds the real antelopev2 CPU embedder.
    """
    from .audit import _resolve_atlas_root

    eff_atlas = atlas_root if atlas_root is not None else _resolve_atlas_root()
    if eff_atlas is None or not Path(eff_atlas).is_dir():
        raise FileNotFoundError("Atlas profiles root not found")
    eff_atlas = Path(eff_atlas)

    if sample < 0:
        raise ValueError("sample must be non-negative (zero samples all images)")
    if out_path is not None:
        target = Path(out_path)
        if target.suffix.lower() != ".json" or target.is_symlink() or ":" in target.name:
            raise ValueError("Identity report requires a regular .json output path")
    profile_dirs = {slug: safe_child(eff_atlas, slug) for slug in ref_slugs}
    for probe in probe_dirs:
        if not Path(probe).is_dir():
            raise FileNotFoundError(f"Probe directory not found: {probe}")

    refs: dict[str, list[tuple[Path, str]]] = {}
    census: dict[str, dict[str, Any]] = {}
    for slug, pdir in profile_dirs.items():
        if not pdir.is_dir():
            census[slug] = {"error": "profile_dir_missing", "path": str(pdir)}
            refs[slug] = []
            continue
        items, tiers = discover_reference_images(pdir)
        refs[slug] = items
        census[slug] = {
            "discovered": len(items),
            "tiers": dict(sorted(tiers.items())),
            "has_stages_dir": (pdir / "media" / "images" / "stages").is_dir(),
        }

    fn = vector_fn if vector_fn is not None else cpu_vector_fn()
    reference_vectors: dict[str, list[Any]] = {}
    for slug, items in refs.items():
        sampled = priority_sample(items, sample)
        reference_vectors[slug] = collect_vectors(sampled, fn)
        census[slug]["sampled"] = len(sampled)
        census[slug]["usable_faces"] = len(reference_vectors[slug])

    probes: list[dict[str, Any]] = []
    for probe in probe_dirs:
        probe_paths = sorted(
            safe_output_path(Path(probe), p.relative_to(probe).as_posix())
            for p in Path(probe).rglob("*")
            if p.is_file() and p.suffix.lower() in IMAGE_EXTS
        )
        sampled = stratified_sample(probe_paths, sample)
        vecs = collect_vectors(sampled, fn)
        entry: dict[str, Any] = {
            "probe_dir": str(probe),
            "probe_images": len(probe_paths),
            "probe_sampled": len(sampled),
            "probe_faces": len(vecs),
        }
        entry.update(
            score_probe(vecs, reference_vectors, match_cos=match_cos, match_margin=match_margin)
        )
        probes.append(entry)

    report: dict[str, Any] = {
        "schema_version": "1.0.0",
        "written_by": WRITTEN_BY,
        "source_evidence": "atlas_profiles+probe_galleries",
        "confidence_tier": "verified_cpu",
        "supersedes_id": None,
        "sample": sample,
        "match_cos": match_cos,
        "match_margin": match_margin,
        "references": census,
        "probes": probes,
    }

    if out_path is not None:
        _atomic_write_json(target, report)
        report["report_path"] = str(target)

    return report


EXIT_BY_VERDICT = {"match": 0, "no_match": 1, "undecidable": 2}


def exit_code_for(report: dict[str, Any]) -> int:
    """match=0, no_match=1, undecidable=2. A data gap is never a crash."""
    codes = [EXIT_BY_VERDICT.get(p.get("verdict"), 2) for p in report.get("probes", [])]
    return max(codes) if codes else 2


def cli_main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `ref-studio identity-check`."""
    parser = argparse.ArgumentParser(
        prog="ref-studio identity-check",
        description="Rank an unknown gallery against Atlas profiles (CPU).",
    )
    parser.add_argument(
        "--probe",
        type=Path,
        action="append",
        required=True,
        help="Unknown gallery directory (repeatable).",
    )
    parser.add_argument(
        "--ref-slug",
        action="append",
        required=True,
        help="Atlas profile slug used as a reference (repeatable).",
    )
    parser.add_argument("--atlas-root", type=Path, default=None)
    parser.add_argument("--sample", type=int, default=DEFAULT_SAMPLE)
    parser.add_argument("--match-cos", type=float, default=DEFAULT_MATCH_COS)
    parser.add_argument("--match-margin", type=float, default=DEFAULT_MATCH_MARGIN)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        report = run_identity_check(
            probe_dirs=args.probe,
            ref_slugs=args.ref_slug,
            atlas_root=args.atlas_root,
            sample=args.sample,
            match_cos=args.match_cos,
            match_margin=args.match_margin,
            out_path=args.out,
        )
    except (OSError, ValueError, ImportError) as exc:
        print(str(exc), file=sys.stderr)
        return 3

    for probe in report["probes"]:
        print(
            f"\n[{Path(probe['probe_dir']).name}] verdict={probe.get('verdict')} "
            f"probe_faces={probe.get('probe_faces')}/{probe.get('probe_sampled')}"
        )
        if probe.get("reason"):
            print(f"  reason: {probe['reason']}")
        for row in probe["ranking"]:
            if row.get("status") != "scored":
                print(f"  {row['slug']:<28} {row['status']}")
                continue
            print(
                f"  {row['slug']:<28} anchor={row['anchor_cos']:.4f} "
                f"med={row['med_cos']:.4f} min={row['min_cos']:.4f} "
                f"pass={row['pass_rate']:.2f} faces={row['scored_faces']}"
            )
        if probe.get("margin") is not None:
            print(f"  margin: {probe['margin']}")
    return exit_code_for(report)


main = cli_main


if __name__ == "__main__":
    raise SystemExit(cli_main())
