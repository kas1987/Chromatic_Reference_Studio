"""Tests for reference_studio.identity_check.

All model-free: vectors are synthesised, so these run on any CPU in milliseconds.
The discovery tests encode the defect this module exists to prevent - a profile
whose stills are only in ``media/images/sources/`` must NOT report zero.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from reference_studio.identity_check import (
    EXCLUDE_STAGE_TOKENS,
    cli_main,
    discover_reference_images,
    exit_code_for,
    priority_sample,
    run_identity_check,
    score_probe,
    stratified_sample,
)

DIM = 512


def _unit(seed: int, dim: int = DIM) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.normal(size=dim).astype(np.float32)
    return v / np.linalg.norm(v)


def _near(seed: int, noise: float = 0.06, dim: int = DIM) -> np.ndarray:
    """A vector close to _unit(seed): same identity, different plate."""
    rng = np.random.default_rng(seed * 7919 + 13)
    v = _unit(seed, dim) + noise * rng.normal(size=dim).astype(np.float32)
    return v / np.linalg.norm(v)


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xd8\xff\xd9")
    return path


def _make_profile(root: Path, slug: str, layout: str, n: int = 4) -> Path:
    pdir = root / slug
    if layout == "stages":
        for i in range(n):
            _touch(pdir / "media" / "images" / "stages" / "10_dup_clean" / f"{i:03d}.jpg")
    elif layout == "sources_only":
        for i in range(n):
            _touch(pdir / "media" / "images" / "sources" / "pornpics" / f"{i:03d}.jpg")
    elif layout == "empty":
        (pdir / "media" / "images").mkdir(parents=True, exist_ok=True)
    return pdir


def test_sources_only_profile_is_discovered_not_zero(tmp_path: Path) -> None:
    """The 72% case: no stages/ dir, stills in sources/. Must not be 0."""
    pdir = _make_profile(tmp_path, "lolly_gartner", "sources_only", n=5)

    items, tiers = discover_reference_images(pdir)

    assert len(items) == 5, "stills in media/images/sources must be discovered"
    assert tiers == {"source_pornpics": 5}
    assert not (pdir / "media" / "images" / "stages").exists()


def test_stage_tier_preferred_over_sources(tmp_path: Path) -> None:
    _make_profile(tmp_path, "kira_queen", "stages", n=3)
    _touch(tmp_path / "kira_queen" / "media" / "images" / "sources" / "pornpics" / "x.jpg")

    items, tiers = discover_reference_images(tmp_path / "kira_queen")

    assert len(items) == 4
    assert tiers["stage_dup_clean"] == 3
    assert tiers["source_pornpics"] == 1
    assert items[0][1] == "stage_dup_clean", "best provenance tier must come first"


def test_reject_stages_never_anchor_identity(tmp_path: Path) -> None:
    pdir = tmp_path / "someone"
    _touch(pdir / "media" / "images" / "stages" / "10_dup_clean" / "a.jpg")
    for name in ("23_reject", "99_discard_pile", "_tmp_scratch"):
        _touch(pdir / "media" / "images" / "stages" / name / "bad.jpg")

    items, _tiers = discover_reference_images(pdir)

    # Compare paths *below* the profile so pytest's own tmp dir name (which
    # contains this test's name) cannot pollute the assertion.
    rels = " ".join(str(Path(p).relative_to(pdir)).replace("\\", "/").casefold() for p, _ in items)
    assert "reject" not in rels
    assert "discard" not in rels
    assert "_tmp" not in rels
    assert rels == "media/images/stages/10_dup_clean/a.jpg"
    assert len(items) == 1
    for token in EXCLUDE_STAGE_TOKENS:
        assert token in str(token)


def test_empty_profile_reports_empty_not_error(tmp_path: Path) -> None:
    pdir = _make_profile(tmp_path, "no_images", "empty")
    items, tiers = discover_reference_images(pdir)
    assert items == [] and tiers == {}


def test_stratified_sample_is_deterministic_and_bounded() -> None:
    seq = list(range(100))
    first = stratified_sample(seq, 10)
    assert first == stratified_sample(seq, 10)
    assert len(first) == 10
    assert first[0] == 0 and first[-1] >= 81
    assert stratified_sample(seq, 0) == seq
    assert stratified_sample(seq[:3], 10) == seq[:3]


def _cluster(seed: int, n: int = 6) -> list[np.ndarray]:
    return [_near(seed, noise=0.06) for _ in range(n)]


def test_match_is_top1_with_decisive_margin() -> None:
    probe = _cluster(seed=1)
    refs = {"lolly_gartner": _cluster(seed=1), "kira_queen": _cluster(seed=42)}

    res = score_probe(probe, refs, match_cos=0.45, match_margin=0.08)

    assert res["verdict"] == "match"
    assert res["top1"]["slug"] == "lolly_gartner"
    assert res["margin"] > 0.08
    assert res["ranking"][0]["slug"] == "lolly_gartner"


def test_no_match_when_every_reference_is_a_stranger() -> None:
    probe = _cluster(seed=7)
    refs = {"x": _cluster(seed=11), "y": _cluster(seed=12)}

    res = score_probe(probe, refs, match_cos=0.45, match_margin=0.08)

    assert res["verdict"] == "no_match"
    assert res["top1"]["anchor_cos"] < 0.45


def test_undecidable_when_top_two_are_too_close() -> None:
    """A high score is not enough - we require separation from the runner-up."""
    probe = _cluster(seed=3)
    refs = {"a": _cluster(seed=3), "b": _cluster(seed=3)}

    res = score_probe(probe, refs, match_cos=0.45, match_margin=0.08)

    assert res["verdict"] == "undecidable"
    assert res["margin"] is not None and res["margin"] < 0.08
    assert "margin" in res["reason"]


def test_undecidable_when_no_reference_has_usable_faces() -> None:
    res = score_probe(
        _cluster(seed=5), {"empty_slug": [], "also_empty": []}, match_cos=0.45, match_margin=0.08
    )
    assert res["verdict"] == "undecidable"
    assert all(r["status"] == "no_usable_reference" for r in res["ranking"])


def test_undecidable_when_probe_has_no_faces() -> None:
    res = score_probe([], {"a": _cluster(seed=1)})
    assert res["verdict"] == "undecidable"
    assert res["ranking"] == []


def test_exit_codes_separate_data_gap_from_failure() -> None:
    assert exit_code_for({"probes": [{"verdict": "match"}]}) == 0
    assert exit_code_for({"probes": [{"verdict": "no_match"}]}) == 1
    assert exit_code_for({"probes": [{"verdict": "undecidable"}]}) == 2
    # Worst probe wins; an undecidable probe must not be reported as success.
    assert exit_code_for({"probes": [{"verdict": "match"}, {"verdict": "undecidable"}]}) == 2
    assert exit_code_for({"probes": []}) == 2


def test_run_identity_check_end_to_end_on_sources_only_profile(tmp_path: Path) -> None:
    """Regression for the reported bug: sources-only reference must still resolve."""
    atlas = tmp_path / "atlas"
    _make_profile(atlas, "lolly_gartner", "sources_only", n=6)
    _make_profile(atlas, "kira_queen", "stages", n=6)

    probe = tmp_path / "probe_plates"
    for i in range(6):
        _touch(probe / f"{i:03d}.jpg")

    by_name = {
        "lolly_gartner": _near(3),
        "kira_queen": _near(9),
    }

    def stub_vector(path: Path):
        text = str(path).replace("\\", "/").casefold()
        for slug, vec in by_name.items():
            if f"atlas/{slug}" in text:
                return vec
        return _near(3) if "probe_plates" in text else None

    report = run_identity_check(
        probe_dirs=[probe],
        ref_slugs=["lolly_gartner", "kira_queen"],
        atlas_root=atlas,
        sample=8,
        vector_fn=stub_vector,
        out_path=tmp_path / "rep.json",
    )

    refs = report["references"]
    assert refs["lolly_gartner"]["discovered"] == 6
    assert refs["lolly_gartner"]["has_stages_dir"] is False
    assert refs["kira_queen"]["has_stages_dir"] is True

    entry = report["probes"][0]
    assert entry["verdict"] == "match", entry
    assert entry["top1"]["slug"] == "lolly_gartner"
    assert exit_code_for(report) == 0

    written = json.loads((tmp_path / "rep.json").read_text(encoding="utf-8"))
    assert written["written_by"] == "reference_studio.identity_check"
    assert written["confidence_tier"] == "verified_cpu"
    assert written["supersedes_id"] is None


def test_cli_reports_undecidable_as_exit_2_not_1(tmp_path: Path, monkeypatch) -> None:
    """A profile with no usable stills is a data gap (2), never a failure (1)."""
    from reference_studio import identity_check as ic

    atlas = tmp_path / "atlas"
    _make_profile(atlas, "empty_slug", "empty")
    probe = tmp_path / "probe"
    _touch(probe / "a.jpg")

    # Never load the real 260MB model in a unit test.
    monkeypatch.setattr(ic, "cpu_vector_fn", lambda *a, **k: lambda p: _near(1))

    exit_code = cli_main(
        [
            "--probe",
            str(probe),
            "--ref-slug",
            "empty_slug",
            "--atlas-root",
            str(atlas),
            "--sample",
            "4",
        ]
    )
    assert exit_code == 2


def test_curated_lock_tier_survives_sampling(tmp_path: Path) -> None:
    """A curated lock must never be thinned by sampling.

    Even-spaced sampling over a large gallery drops a small trailing tier, because
    its indices never land on a sample point. The lock would then be "discovered"
    in the census while contributing zero vectors to the anchor.
    """
    pdir = _make_profile(tmp_path, "kira_queen", "stages", n=200)
    lock = pdir / "media" / "images" / "collections" / "char_lora" / "face_lock"
    for i in range(6):
        _touch(lock / f"lock_{i:02d}.jpg")

    items, tiers = discover_reference_images(pdir)
    assert tiers["collection_face_lock"] == 6, "curated lock must be discovered"

    sampled = priority_sample(items, 8)
    assert len(sampled) == 8, "sample budget must be honoured exactly"
    assert sum(1 for p in sampled if p.name.startswith("lock_")) == 6, (
        "every lock plate must survive sampling"
    )
    assert sum(1 for p in sampled if p.name.startswith("lock_")) < len(items)


def test_priority_sample_matches_stratified_without_a_lock(tmp_path: Path) -> None:
    """Profiles with no curated lock must behave exactly as before."""
    pdir = _make_profile(tmp_path, "no_lock", "stages", n=10)

    items, _tiers = discover_reference_images(pdir)

    assert priority_sample(items, 4) == stratified_sample([p for p, _ in items], 4)


def test_full_lock_never_adds_the_bulk_gallery() -> None:
    items = [(Path("bulk"), "stage_inbox")] + [
        (Path(str(i)), "collection_face_lock") for i in range(3)
    ]
    assert priority_sample(items, 2) == [Path("0"), Path("1")]
    assert priority_sample(items, 3) == [Path("0"), Path("1"), Path("2")]
    assert len(priority_sample(items, 0)) == 4


def test_rejected_only_gallery_stays_empty(tmp_path: Path) -> None:
    _touch(tmp_path / "media/images/stages/99_reject/a.jpg")
    _touch(tmp_path / "media/images/sources/user_uploads/trash/a.jpg")
    assert discover_reference_images(tmp_path) == ([], {})


def test_nonfinite_or_zero_vectors_cannot_match() -> None:
    for bad in ([0, 0], [float("nan"), 0]):
        assert score_probe([bad], {"a": [[1, 0]]})["verdict"] == "undecidable"
    assert score_probe([[3, 0]], {"a": [[2, 0]]})["top1"]["anchor_cos"] == 1
    assert score_probe([[1, 0]], {"a": [[1, 0.001]]}, match_cos=1)["verdict"] == "no_match"


def test_unsafe_identity_arguments_rejected_before_loading_models(tmp_path: Path) -> None:
    for slug in ("../other", "nested/slug", "C:folder", "NUL", "folder:stream"):
        with pytest.raises(ValueError):
            run_identity_check(probe_dirs=[], ref_slugs=[slug], atlas_root=tmp_path)
    with pytest.raises(ValueError, match="json"):
        run_identity_check(
            probe_dirs=[], ref_slugs=[], atlas_root=tmp_path, out_path=tmp_path / "test.db"
        )
