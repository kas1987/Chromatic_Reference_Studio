from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from studio_review import collical_calibration_shadow as shadow
from tests.collical_fixtures import Contract, make_manifest


def read_counts(index):
    with closing(sqlite3.connect(index)) as con:
        return tuple(
            con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("event", "still", "aggregate", "checkpoint")
        )


def test_metric_scope_abstention_and_idempotent_replay(tmp_path):
    manifest = make_manifest(tmp_path, "a")
    index = tmp_path / "shadow.db"
    assert shadow.build_index(manifest, index, Contract()) == {
        "events": 2,
        "stills": 1,
        "aggregates": 1,
    }
    with closing(sqlite3.connect(index)) as con:
        before = con.execute(
            "SELECT event_id,payload FROM event ORDER BY event_id"
        ).fetchall()
        aggregate = json.loads(
            con.execute("SELECT payload FROM aggregate").fetchone()[0]
        )
    records = [json.loads(row[1]) for row in before]
    assert {event["source_record_id"] for event in records} == {"still-a"}
    assert {event["run_id"] for event in records} == {"run-a"}
    assert {event["cell_key"] for event in records} == {"calibration:cell-1"}
    metrics = {
        name: value for event in records for name, value in event["metrics"].items()
    }
    assert metrics["calibration.drop"] == {
        "value": 0.3,
        "confidence": "high",
        "reliable": True,
        "source": "cpu_geometry",
        "unit": "ratio",
    }
    assert metrics["calibration.upper_slope"]["value"] is None
    assert metrics["calibration.upper_slope"]["reliable"] is False
    assert metrics["calibration.upper_slope"]["reason"] == "side view"
    assert aggregate["cell_key"] == "cell-1"
    assert aggregate["n_reliable_pairs"] == 1
    shadow.build_index(manifest, index, Contract())
    with closing(sqlite3.connect(index)) as con:
        assert (
            con.execute(
                "SELECT event_id,payload FROM event ORDER BY event_id"
            ).fetchall()
            == before
        )
    assert read_counts(index) == (2, 1, 1, 1)


@pytest.mark.parametrize(
    "stage,expected",
    [
        ("before_commit", (2, 1, 1, 1)),
        ("after_commit", (4, 2, 2, 2)),
    ],
)
def test_abrupt_termination_and_resume(tmp_path, stage, expected):
    first = make_manifest(tmp_path, "a")
    second = make_manifest(tmp_path, "b")
    index = tmp_path / "shadow.db"
    shadow.build_index(first, index, Contract())
    child_code = """
import os, sys
from pathlib import Path
from studio_review.collical_calibration_shadow import build_index
class Contract:
    REGISTRY = {"metrics": {"calibration.drop": {"unit":"ratio"}, "calibration.upper_slope": {"unit":"degree"}}}
    def validate_event(self, event): return []
def fail(stage):
    if stage == sys.argv[3]: os._exit(77)
build_index(Path(sys.argv[1]), Path(sys.argv[2]), Contract(), fail)
"""
    child = subprocess.run(
        [sys.executable, "-B", "-c", child_code, str(second), str(index), stage],
        cwd=Path(__file__).resolve().parent.parent,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert child.returncode == 77, child.stderr
    assert read_counts(index) == expected
    shadow.build_index(second, index, Contract())
    assert read_counts(index) == (4, 2, 2, 2)
    shadow.build_index(second, index, Contract())
    assert read_counts(index) == (4, 2, 2, 2)


def test_conflict_rolls_back_and_unverified_sources_rejected(tmp_path):
    manifest = make_manifest(tmp_path, "a")
    index = tmp_path / "shadow.db"
    shadow.build_index(manifest, index, Contract())
    with closing(sqlite3.connect(index)) as con, con:
        con.execute(
            "UPDATE event SET payload = 'changed' WHERE event_id=(SELECT MIN(event_id) FROM event)"
        )
    with pytest.raises(ValueError, match="event_id_conflict"):
        shadow.build_index(manifest, index, Contract())
    assert read_counts(index) == (2, 1, 1, 1)
    source = manifest.parent / "calibration.db"
    with closing(sqlite3.connect(source)) as con, con:
        con.execute("UPDATE still_calibration_metric SET extractor_source='unknown'")
    data = json.loads(manifest.read_text())
    data["entries"][0]["sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="unverified metric source"):
        shadow.build_index(manifest, tmp_path / "bad.db", Contract())


def test_snapshot_hash_change_stops_without_index(tmp_path):
    manifest = make_manifest(tmp_path, "a")
    source = manifest.parent / "calibration.db"
    with closing(sqlite3.connect(source)) as con, con:
        con.execute("UPDATE cui_execution_run SET cohort_slug='changed'")
    index = tmp_path / "shadow.db"
    with pytest.raises(ValueError, match="snapshot_hash_mismatch"):
        shadow.build_index(manifest, index, Contract())
    assert not index.exists()


def test_explicit_correction_links_prior_event_and_replays(tmp_path):
    first = make_manifest(tmp_path, "a")
    index = tmp_path / "shadow.db"
    shadow.build_index(first, index, Contract())
    prior_hash = json.loads(first.read_text())["entries"][0]["sha256"]
    second = make_manifest(tmp_path, "b")
    source = second.parent / "calibration.db"
    with closing(sqlite3.connect(source)) as con, con:
        con.execute("UPDATE cui_execution_run SET run_id='run-a'")
        con.execute("UPDATE cui_generated_still SET still_id='still-a', run_id='run-a'")
        con.execute("UPDATE still_calibration_metric SET still_id='still-a'")
        con.execute(
            "UPDATE still_calibration_metric SET metric_value=0.4 WHERE metric_name='drop'"
        )
    data = json.loads(second.read_text())
    data["entries"][0]["sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    second.write_text(json.dumps(data), encoding="utf-8")
    shadow.build_index(second, index, Contract(), supersedes_snapshot=prior_hash)
    shadow.build_index(second, index, Contract(), supersedes_snapshot=prior_hash)
    with closing(sqlite3.connect(index)) as con:
        rows = [json.loads(row[0]) for row in con.execute("SELECT payload FROM event")]
    original = next(
        e for e in rows if e["metrics"].get("calibration.drop", {}).get("value") == 0.3
    )
    corrected = next(
        e for e in rows if e["metrics"].get("calibration.drop", {}).get("value") == 0.4
    )
    assert corrected["provenance"]["supersedes_id"] == original["event_id"]
    assert len(rows) == 4
    with pytest.raises(ValueError, match="prior snapshot is not indexed"):
        shadow.build_index(second, index, Contract(), supersedes_snapshot="absent")


def test_correction_with_changed_scope_is_rejected(tmp_path):
    first = make_manifest(tmp_path, "a")
    index = tmp_path / "shadow.db"
    shadow.build_index(first, index, Contract())
    prior_hash = json.loads(first.read_text())["entries"][0]["sha256"]
    second = make_manifest(tmp_path, "b")
    source = second.parent / "calibration.db"
    with closing(sqlite3.connect(source)) as con, con:
        con.execute(
            "UPDATE cui_generated_still SET still_id='still-a', cell_key='other-cell'"
        )
        con.execute("UPDATE still_calibration_metric SET still_id='still-a'")
    data = json.loads(second.read_text())
    data["entries"][0]["sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    second.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="correction scope mismatch"):
        shadow.build_index(second, index, Contract(), supersedes_snapshot=prior_hash)
    assert read_counts(index) == (2, 1, 1, 1)


def test_first_capture_interrupted_before_commit_can_resume(tmp_path):
    manifest = make_manifest(tmp_path, "first")
    index = tmp_path / "new-shadow.db"
    child_code = """
import os, sys
from pathlib import Path
from studio_review.collical_calibration_shadow import build_index
class Contract:
    REGISTRY = {"metrics": {"calibration.drop": {"unit":"ratio"}, "calibration.upper_slope": {"unit":"degree"}}}
    def validate_event(self, event): return []
def fail(stage):
    if stage == "before_commit": os._exit(77)
build_index(Path(sys.argv[1]), Path(sys.argv[2]), Contract(), fail)
"""
    child = subprocess.run(
        [sys.executable, "-B", "-c", child_code, str(manifest), str(index)],
        cwd=Path(__file__).resolve().parent.parent,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert child.returncode == 77, child.stderr
    assert read_counts(index) == (0, 0, 0, 0)
    shadow.build_index(manifest, index, Contract())
    assert read_counts(index) == (2, 1, 1, 1)


def test_identical_snapshot_with_new_manifest_time_reuses_events(tmp_path):
    manifest = make_manifest(tmp_path, "same")
    index = tmp_path / "shadow.db"
    shadow.build_index(manifest, index, Contract())
    with closing(sqlite3.connect(index)) as con:
        before = con.execute(
            "SELECT event_id,payload FROM event ORDER BY event_id"
        ).fetchall()
    data = json.loads(manifest.read_text())
    data["created_utc"] = "2026-11-30T12:00:00Z"
    manifest.write_text(json.dumps(data))
    shadow.build_index(manifest, index, Contract())
    with closing(sqlite3.connect(index)) as con:
        assert (
            con.execute(
                "SELECT event_id,payload FROM event ORDER BY event_id"
            ).fetchall()
            == before
        )
    assert read_counts(index) == (2, 1, 1, 1)


def test_side_asymmetry_and_view_fail_closed(tmp_path):
    manifest = make_manifest(tmp_path, "side")
    source = manifest.parent / "calibration.db"
    with closing(sqlite3.connect(source)) as con, con:
        con.execute(
            "INSERT INTO still_calibration_metric VALUES "
            "('still-side','asymmetry',0.2,'high',1,'cpu_geometry','')"
        )
    data = json.loads(manifest.read_text())
    data["entries"][0]["sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="side-view asymmetry"):
        shadow.build_index(manifest, tmp_path / "side-index.db", Contract())
    with closing(sqlite3.connect(source)) as con, con:
        con.execute(
            "DELETE FROM still_calibration_metric WHERE metric_name='asymmetry'"
        )
        con.execute("UPDATE cui_generated_still SET resolved_view='two_breast'")
    data["entries"][0]["sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="side view must"):
        shadow.build_index(manifest, tmp_path / "side-index.db", Contract())
