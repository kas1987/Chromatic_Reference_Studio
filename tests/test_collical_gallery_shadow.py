from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing

import pytest

from studio_review import collical_gallery_shadow as shadow


class Contract:
    def validate_event(self, event):
        return []


class IntakeHelper:
    def completed_empty_intake(self, path, slug):
        return False


@pytest.fixture
def inputs(tmp_path):
    central = tmp_path / "central.db"
    profile = tmp_path / "profile.db"
    with sqlite3.connect(central) as con:
        con.execute(
            "CREATE TABLE image_file (slug TEXT, asset_id TEXT, asset_status TEXT)"
        )
        con.executemany(
            "INSERT INTO image_file VALUES (?, ?, ?)",
            [
                ("sample", "one", "present"),
                ("sample", "two", "present"),
                ("sample", "gone", "missing"),
                ("sample", "", "unregistered"),
                ("other", "other", "present"),
            ],
        )
    with sqlite3.connect(profile) as con:
        con.execute(
            "CREATE TABLE image (relative_path TEXT, sha256 TEXT, role TEXT, "
            "keeper_path TEXT, visual_keeper_path TEXT, dhash TEXT)"
        )
        con.executemany(
            "INSERT INTO image VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("a", "sha1", "keeper", "a", "a", "0000000000000000"),
                ("b", "sha1", "duplicate", "a", "a", "000000000000001f"),
                ("c", "sha2", "keeper", "c", "a", "00000000000003ff"),
            ],
        )

    def entry(name, path):
        return {
            "name": name,
            "source": str(path),
            "status": "ok",
            "snapshot": path.name,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }

    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "created_utc": "2026-11-29T19:17:02+00:00",
                "entries": [
                    entry("central_gallery", central),
                    entry("profile/sample", profile),
                ],
            }
        ),
        encoding="utf-8",
    )
    return manifest, central, profile


def events(index):
    with closing(sqlite3.connect(index)) as con:
        return [
            json.loads(row[0])
            for row in con.execute("SELECT payload FROM event ORDER BY event_id")
        ]


def test_counts_and_replay(inputs, tmp_path):
    manifest, _, _ = inputs
    index = tmp_path.parent / (tmp_path.name + "-index.db")
    first = shadow.build_index(manifest, index, Contract(), IntakeHelper())
    before = events(index)
    assert first == {"events": 6, "profiles": 2, "unavailable": 2}
    assert {
        k: v["value"]
        for event in before
        if event["slug"] == "sample"
        for k, v in event["metrics"].items()
    } == {
        "gallery.registered_images": 2,
        "gallery.exact_keepers": 2,
        "gallery.visual_keepers": 1,
    }
    shadow.build_index(manifest, index, Contract(), IntakeHelper())
    assert events(index) == before


def test_incompatible_profile_is_unavailable_independently(inputs, tmp_path):
    manifest, _, profile = inputs
    with sqlite3.connect(profile) as con:
        con.execute("DROP TABLE image")
        con.execute("CREATE TABLE image (relative_path TEXT)")
    data = json.loads(manifest.read_text())
    data["entries"][1]["sha256"] = hashlib.sha256(profile.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(data), encoding="utf-8")
    index = tmp_path.parent / (tmp_path.name + "-index.db")
    result = shadow.build_index(manifest, index, Contract(), IntakeHelper())
    assert result["unavailable"] == 4
    by_name = {
        k: v
        for event in events(index)
        if event["slug"] == "sample"
        for k, v in event["metrics"].items()
    }
    assert by_name["gallery.registered_images"]["value"] == 2
    assert (
        by_name["gallery.exact_keepers"]["unavailable_reason"] == "schema_incompatible"
    )
    assert by_name["gallery.visual_keepers"]["value"] is None


def test_unverified_empty_and_completed_empty(inputs):
    _, _, profile = inputs
    with sqlite3.connect(profile) as con:
        con.execute("DELETE FROM image")
    assert shadow._keepers(profile, "sample", IntakeHelper()) == (
        (None, "empty_completion_unverified"),
        (None, "empty_completion_unverified"),
    )

    class Completed:
        def completed_empty_intake(self, path, slug):
            return True

    assert shadow._keepers(profile, "sample", Completed()) == ((0, None), (0, None))


def test_broken_references_stop_ingestion(inputs, tmp_path):
    manifest, _, profile = inputs
    with sqlite3.connect(profile) as con:
        con.execute(
            "UPDATE image SET visual_keeper_path='missing' WHERE relative_path='b'"
        )
    data = json.loads(manifest.read_text())
    data["entries"][1]["sha256"] = hashlib.sha256(profile.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(data), encoding="utf-8")
    index = tmp_path.parent / (tmp_path.name + "-index.db")
    with pytest.raises(ValueError, match="keeper_integrity_failure"):
        shadow.build_index(manifest, index, Contract(), IntakeHelper())
    assert not index.exists()


def test_hash_mismatch_and_source_write_protection(inputs, tmp_path):
    manifest, central, profile = inputs
    with sqlite3.connect(profile) as con:
        con.execute("DELETE FROM image")
    index = tmp_path.parent / (tmp_path.name + "-index.db")
    with pytest.raises(ValueError, match="snapshot_hash_mismatch"):
        shadow.build_index(manifest, index, Contract(), IntakeHelper())
    assert not index.exists()
    with pytest.raises(ValueError, match="index must"):
        shadow.build_index(manifest, central, Contract(), IntakeHelper())


def test_missing_central_does_not_hide_valid_profile_counts(inputs, tmp_path):
    manifest, _, _ = inputs
    data = json.loads(manifest.read_text())
    data["entries"][0]["status"] = "missing"
    manifest.write_text(json.dumps(data), encoding="utf-8")
    index = tmp_path.parent / (tmp_path.name + "-index.db")
    result = shadow.build_index(manifest, index, Contract(), IntakeHelper())
    assert result == {"events": 3, "profiles": 1, "unavailable": 1}
    by_name = {k: v for event in events(index) for k, v in event["metrics"].items()}
    assert (
        by_name["gallery.registered_images"]["unavailable_reason"] == "source_missing"
    )
    assert by_name["gallery.exact_keepers"]["value"] == 2
    assert by_name["gallery.visual_keepers"]["value"] == 1


def test_source_only_slug_is_not_omitted(inputs, tmp_path):
    manifest, _, _ = inputs
    index = tmp_path.parent / (tmp_path.name + "-index.db")
    shadow.build_index(manifest, index, Contract(), IntakeHelper())
    other = {
        k: v
        for event in events(index)
        if event["slug"] == "other"
        for k, v in event["metrics"].items()
    }
    assert other["gallery.registered_images"]["value"] == 1
    assert other["gallery.exact_keepers"]["unavailable_reason"] == "source_missing"
    assert other["gallery.visual_keepers"]["unavailable_reason"] == "source_missing"


def test_query_returns_only_requested_slug(inputs, tmp_path):
    manifest, _, _ = inputs
    index = tmp_path.parent / (tmp_path.name + "-index.db")
    shadow.build_index(manifest, index, Contract(), IntakeHelper())
    result = shadow.query_events(index, "sample")
    assert len(result) == 3
    assert {event["slug"] for event in result} == {"sample"}
    assert shadow.query_events(index, "absent") == []


def test_corrupt_profile_reports_unavailable(inputs, tmp_path):
    manifest, _, profile = inputs
    profile.write_bytes(b"not a sqlite database")
    data = json.loads(manifest.read_text())
    data["entries"][1]["sha256"] = hashlib.sha256(profile.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(data), encoding="utf-8")
    index = tmp_path.parent / (tmp_path.name + "-index.db")
    shadow.build_index(manifest, index, Contract(), IntakeHelper())
    metrics = {
        name: value
        for event in shadow.query_events(index, "sample")
        for name, value in event["metrics"].items()
    }
    assert metrics["gallery.registered_images"]["value"] == 2
    assert metrics["gallery.exact_keepers"]["unavailable_reason"] == "source_corrupt"
    assert metrics["gallery.visual_keepers"]["value"] is None


def test_unreadable_profile_does_not_hide_registered_count(
    inputs, tmp_path, monkeypatch
):
    manifest, _, profile = inputs
    original_open = shadow._open_snapshot

    def fail_profile(path):
        if path == profile:
            raise sqlite3.OperationalError("permission denied")
        return original_open(path)

    monkeypatch.setattr(shadow, "_open_snapshot", fail_profile)
    index = tmp_path.parent / (tmp_path.name + "-index.db")
    shadow.build_index(manifest, index, Contract(), IntakeHelper())
    metrics = {
        name: value
        for event in shadow.query_events(index, "sample")
        for name, value in event["metrics"].items()
    }
    assert metrics["gallery.registered_images"]["value"] == 2
    assert metrics["gallery.exact_keepers"]["unavailable_reason"] == "source_unreadable"


def test_visual_components_detect_false_merge_and_split():
    rows = [
        ("a", "a", "0000000000000000"),
        ("b", "a", "000000000000001f"),
        ("c", "a", "00000000000003ff"),
        ("blank", "blank", ""),
    ]
    assert shadow._visual_components_match(rows)
    assert not shadow._visual_components_match(rows[:3] + [("blank", "a", "")])
    assert not shadow._visual_components_match(
        [rows[0], ("b", "b", rows[1][2]), rows[2]]
    )
    assert not shadow._visual_components_match([("x", "x", "invalid")])
