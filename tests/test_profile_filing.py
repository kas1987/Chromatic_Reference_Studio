"""Tests for ref-studio file-profile (temp dirs only)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from reference_studio import profile_filing


def _write_jpeg(path: Path, color: tuple[int, int, int] = (40, 50, 60)) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (48, 64), color).save(path, format="JPEG")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _profile_tree(atlas_root: Path, slug: str) -> Path:
    return atlas_root / slug


def _write_plate(
    img: Path,
    *,
    fine_act: str = "oral_penetration_penis",
    framing: str = "close-up",
) -> None:
    img.with_name(f"{img.stem}.plate.json").write_text(
        json.dumps(
            {
                "act_group": "oral",
                "fine_act": fine_act,
                "framing": framing,
                "krea_sentence": "",
            }
        ),
        encoding="utf-8",
    )


def test_plate_json_files_to_oral_and_leaves_comma_line(tmp_path: Path) -> None:
    atlas = tmp_path / "atlas"
    ref = tmp_path / "ref_lib"
    ref.mkdir()
    slug = "demo_prof"
    prof = _profile_tree(atlas, slug)
    stage = prof / "media" / "images" / "stages" / "10_dup_clean"
    img = stage / "oral_still.jpg"
    digest = _write_jpeg(img)
    _write_plate(img)
    comma = prof / "media" / "images" / "lane_review" / "Act" / "Blowjob" / "oral_still.txt"
    comma.parent.mkdir(parents=True)
    comma.write_text("Blowjob, close-up", encoding="utf-8")
    review_img = comma.with_suffix(".jpg")
    review_img.write_bytes(img.read_bytes())

    dry = profile_filing.file_profile(slug, atlas_root=atlas, ref_root=ref, apply=False)
    assert dry["mode"] == "dry_run"
    assert dry["pending"] == 1
    assert img.is_file()

    applied = profile_filing.file_profile(slug, atlas_root=atlas, ref_root=ref, apply=True)
    assert applied.get("exit_code", 0) == 0
    assert applied["moved"] == 1
    assert not img.is_file()
    assert not review_img.is_file()
    assert comma.is_file()
    expected = (
        ref
        / "catalog"
        / "acts"
        / "oral"
        / f"oral__oral_penetration_penis__close_up__{digest[:8]}.jpg"
    )
    assert expected.is_file()
    assert expected.with_name(f"{expected.stem}.plate.json").is_file()
    assert not expected.with_suffix(".txt").is_file()
    manifest = json.loads((prof / "metadata" / "plate_filing.json").read_text(encoding="utf-8"))
    assert len(manifest["moved"]) == 1
    assert manifest["moved"][0]["act_group"] == "oral"


def test_no_act_stays_in_dup_clean_and_lists_waiting(tmp_path: Path) -> None:
    atlas = tmp_path / "atlas"
    ref = tmp_path / "ref_lib"
    ref.mkdir()
    slug = "waiting_prof"
    prof = _profile_tree(atlas, slug)
    stage = prof / "media" / "images" / "stages" / "10_dup_clean"
    img = stage / "mystery.jpg"
    _write_jpeg(img)

    summary = profile_filing.file_profile(slug, atlas_root=atlas, ref_root=ref, apply=True)
    assert summary.get("exit_code", 0) == 0
    assert summary["moved"] == 0
    assert img.is_file()
    manifest = json.loads((prof / "metadata" / "plate_filing.json").read_text(encoding="utf-8"))
    assert len(manifest["waiting"]) == 1
    assert manifest["waiting"][0]["relative_path"].endswith("mystery.jpg")


def test_existing_sha256_skipped_without_touching_library_plate(tmp_path: Path) -> None:
    atlas = tmp_path / "atlas"
    ref = tmp_path / "ref_lib"
    ref.mkdir()
    slug = "skip_prof"
    prof = _profile_tree(atlas, slug)
    stage = prof / "media" / "images" / "stages" / "10_dup_clean"
    img = stage / "dup.jpg"
    digest = _write_jpeg(img)
    _write_plate(img, framing="frame")

    existing_id = f"oral__blowjob__frame__{digest[:8]}"
    existing_meta = {
        "id": existing_id,
        "file": f"catalog/acts/oral/{existing_id}.jpg",
        "sha256": digest,
        "axes": {"act_group": "oral", "visual_act": "blowjob", "framing": "frame"},
    }
    (ref / "catalog" / "acts" / "oral").mkdir(parents=True)
    (ref / "catalog" / "acts" / "oral" / f"{existing_id}.jpg").write_bytes(img.read_bytes())
    (ref / "index.json").write_text(
        json.dumps({"items": [existing_meta]}),
        encoding="utf-8",
    )

    summary = profile_filing.file_profile(slug, atlas_root=atlas, ref_root=ref, apply=True)
    assert summary.get("exit_code", 0) == 0
    assert img.is_file()
    manifest = json.loads((prof / "metadata" / "plate_filing.json").read_text(encoding="utf-8"))
    assert len(manifest["skipped_existing"]) == 1
    index_after = json.loads((ref / "index.json").read_text(encoding="utf-8"))
    assert index_after["items"][0]["id"] == existing_id


def test_apply_stops_on_io_error_keeps_prior_move(tmp_path: Path) -> None:
    atlas = tmp_path / "atlas"
    ref = tmp_path / "ref_lib"
    ref.mkdir()
    slug = "io_prof"
    prof = _profile_tree(atlas, slug)
    stage = prof / "media" / "images" / "stages" / "10_dup_clean"
    first = stage / "first.jpg"
    second = stage / "second.jpg"
    _write_jpeg(first)
    _write_jpeg(second, color=(90, 20, 10))
    for path in (first, second):
        _write_plate(path, framing="frame")

    real_move = profile_filing._move_or_copy_verify

    def flaky_move(src: Path, dest: Path) -> None:
        if src.name == "second.jpg":
            raise OSError("simulated disk failure")
        real_move(src, dest)

    with patch.object(profile_filing, "_move_or_copy_verify", side_effect=flaky_move):
        summary = profile_filing.file_profile(slug, atlas_root=atlas, ref_root=ref, apply=True)
        assert summary.get("exit_code") == 1
        assert summary["moved"] == 1
        assert summary["failed_file"] == "second.jpg"

        code = profile_filing.cli_main(
            ["io_prof", "--atlas-root", str(atlas), "--root", str(ref), "--apply"],
        )
        assert code == 1

    assert not first.is_file()
    assert second.is_file()
    assert len(list((ref / "catalog" / "acts" / "oral").glob("*.jpg"))) == 1