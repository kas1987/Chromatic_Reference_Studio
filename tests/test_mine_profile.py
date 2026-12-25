"""Tests for ref-studio mine-profile (temp dirs only)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from reference_studio import mine_profile


def _crosswalk(path: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "visual_acts": {
                    "oral_penetration_penis": {
                        "micro_tags": ["Blowjob", "Oral Sex Male Receiving", "Penis In Mouth"]
                    },
                    "hand_stimulation": {"micro_tags": ["Handjob"]},
                    "anal_penetration": {
                        "micro_tags": ["Anal Sex", "Anal Penetration", "Penis In Ass"]
                    },
                    "double_anal_penetration": {
                        "micro_tags": ["Double Penetration", "Anal Sex", "Penis In Ass"]
                    },
                    "triple_penetration": {"micro_tags": ["Triple Penetration"]},
                    "triple_anal_penetration": {"micro_tags": ["Triple Penetration"]},
                    "semen_exchange_oral": {"micro_tags": []},
                }
            }
        ),
        encoding="utf-8",
    )
    return path


def _still(profile: Path, name: str, line: str | None) -> Path:
    img = profile / "media" / "images" / "stages" / "10_dup_clean" / name
    img.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (16, 16), (20, 30, 40)).save(img, format="JPEG")
    if line is not None:
        txt = profile / "media" / "images" / "lane_review" / "Act" / "Blowjob" / f"{img.stem}.txt"
        txt.parent.mkdir(parents=True, exist_ok=True)
        txt.write_text(line, encoding="utf-8")
    return img


def test_mine_writes_plate_json_and_leaves_txt(tmp_path: Path) -> None:
    atlas = tmp_path / "atlas"
    slug = "whitney"
    prof = atlas / slug
    crosswalk = _crosswalk(tmp_path / "crosswalk.json")
    img = _still(
        prof,
        "oral.jpg",
        (
            "whitney westgate, 1girl, 1boy, Blowjob, Oral Sex Male Receiving, "
            "Penis In Mouth, close-up, outdoor"
        ),
    )
    txt = prof / "media" / "images" / "lane_review" / "Act" / "Blowjob" / "oral.txt"

    dry = mine_profile.mine_profile(slug, atlas_root=atlas, crosswalk_path=crosswalk, apply=False)
    assert dry["pending"] == 1
    assert not img.with_name("oral.plate.json").exists()

    applied = mine_profile.mine_profile(
        slug, atlas_root=atlas, crosswalk_path=crosswalk, apply=True
    )
    assert applied["written"] == 1
    assert txt.is_file()
    record = json.loads(img.with_name("oral.plate.json").read_text(encoding="utf-8"))
    assert record["fine_act"] == "oral_penetration_penis"
    assert record["act_group"] == "oral"
    assert record["framing"] == "close-up"
    assert record["krea_sentence"] == ""
    assert record["confidence_tier"] == "draft_llm"
    assert record["source_evidence"].endswith("oral.txt")
    assert record["written_by"] == "reference_studio.mine_profile"


def test_ambiguous_and_empty_lines_stay_waiting(tmp_path: Path) -> None:
    atlas = tmp_path / "atlas"
    slug = "wait"
    prof = atlas / slug
    crosswalk = _crosswalk(tmp_path / "crosswalk.json")
    ambiguous = _still(prof, "both.jpg", "Triple Penetration, close-up")
    missing = _still(prof, "none.jpg", None)
    hand = _still(prof, "hand.jpg", "Handjob, from side")

    summary = mine_profile.mine_profile(
        slug, atlas_root=atlas, crosswalk_path=crosswalk, apply=True
    )
    assert summary["written"] == 1
    assert summary["waiting"] == 2
    assert not ambiguous.with_name("both.plate.json").exists()
    assert not missing.with_name("none.plate.json").exists()
    hand_record = json.loads(hand.with_name("hand.plate.json").read_text(encoding="utf-8"))
    assert hand_record["fine_act"] == "hand_stimulation"
    assert hand_record["act_group"] == "hands_and_feet"
    assert hand_record["framing"] == "from side"

@pytest.mark.parametrize("name", ["../other", "nested/slug", "D:alt", "test:ads", "NUL.txt"])
def test_profile_plan_is_confined_to_one_folder(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError):
        mine_profile.build_mine_plan(name, atlas_root=tmp_path, visual_acts={})
