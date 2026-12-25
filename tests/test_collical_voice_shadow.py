from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import ClassVar

import pytest

from studio_review import collical_voice_shadow as shadow


class Contract:
    REGISTRY: ClassVar[dict] = {
        "metrics": {
            "voice.f0": {"unit": "Hz"},
            "voice.loudness": {"unit": "LUFS"},
            "voice.active_rms": {"unit": "dBFS"},
        }
    }

    def validate_event(self, event):
        return [] if event["observed_at"].endswith("Z") else ["invalid timestamp"]


def make_manifest(root: Path, suffix: str) -> Path:
    folder = root / suffix
    folder.mkdir()
    source = folder / "voice.db"
    with closing(sqlite3.connect(source)) as con, con:
        con.execute(
            "CREATE TABLE register (register_id TEXT,slug TEXT,label TEXT,f0_min_hz REAL,f0_max_hz REAL,lufs_min REAL,lufs_max REAL)"
        )
        con.execute(
            "CREATE TABLE clip (sha256 TEXT,slug TEXT,register_id TEXT,status TEXT,updated_at TEXT)"
        )
        con.execute(
            "CREATE TABLE metric (sha256 TEXT,f0_hz REAL,lufs REAL,active_rms_dbfs REAL,extractor TEXT,extracted_at TEXT)"
        )
        con.execute("CREATE TABLE atlas_profile_link (slug TEXT,atlas_slug TEXT)")
        con.executemany(
            "INSERT INTO register VALUES (?, 'person', ?, 100, 300, NULL, NULL)",
            [
                ("person:one", "one"),
                ("person:two", "two"),
            ],
        )
        con.execute("INSERT INTO atlas_profile_link VALUES ('person', 'atlas_person')")
        items = [
            ("a", "person:one", "in_register"),
            ("b", "person:two", "drift"),
            ("c", None, "candidate"),
            ("d", None, "rejected"),
            ("e", "person:one", "candidate"),
            ("f", "person:two", "candidate"),
        ]
        for prefix, register_id, status in items:
            digest = prefix * 63 + suffix
            con.execute(
                "INSERT INTO clip VALUES (?, 'person', ?, ?, '2026-11-29T00:00:00Z')",
                (digest, register_id, status),
            )
            if prefix != "e":
                con.execute(
                    "INSERT INTO metric VALUES (?, ?, ?, ?, ?, '2026-11-29T00:00:00Z')",
                    (
                        digest,
                        None if prefix == "b" else 200,
                        -18.0,
                        -20.0,
                        "untrusted" if prefix == "f" else "librosa+opensmile",
                    ),
                )
    manifest = folder / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "created_utc": "2026-11-29T19:17:02Z",
                "entries": [
                    {
                        "name": "voice",
                        "status": "ok",
                        "snapshot": "voice.db",
                        "source": str(source),
                        "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return manifest


def read_index(index):
    with closing(sqlite3.connect(index)) as con:
        return {
            t: con.execute(f"SELECT * FROM {t} ORDER BY 1,2").fetchall()
            for t in ("register", "clip", "event", "checkpoint")
        }


def test_register_isolation_missing_and_replay(tmp_path):
    manifest = make_manifest(tmp_path, "1")
    index = tmp_path / "index.db"
    result = shadow.build_index(manifest, index, Contract())
    assert result == {
        "registers": 2,
        "clips": 6,
        "events": 16,
        "unassigned": 2,
        "rejected": 1,
        "missing_metrics": 1,
        "unverified_extractors": 1,
    }
    before = read_index(index)
    events = [json.loads(row[1]) for row in before["event"]]
    assert {e["register_id"] for e in events} == {"person:one", "person:two"}
    assert {e["source_record_id"][0] for e in events} == {"a", "b", "e", "f"}
    assert all(
        e["slug"] == "person" and e["atlas_slug"] == "atlas_person" for e in events
    )
    grouped = {
        (e["source_record_id"][0], next(iter(e["metrics"]))): next(
            iter(e["metrics"].values())
        )
        for e in events
    }
    assert grouped[("a", "voice.f0")]["value"] == 200
    assert grouped[("a", "voice.f0")]["confidence"] == "low"
    assert grouped[("a", "voice.f0")]["reliable"] is False
    assert grouped[("a", "voice.loudness")]["unit"] == "LUFS"
    assert grouped[("a", "voice.active_rms")]["unit"] == "dBFS"
    assert grouped[("b", "voice.f0")]["confidence"] == "abstained"
    assert grouped[("b", "voice.f0")]["reason"] == "not_measured"
    assert grouped[("e", "voice.f0")]["reason"] == "metric_record_missing"
    assert grouped[("f", "voice.f0")]["reason"] == "extractor_unverified"
    assert grouped[("b", "voice.register_status")]["value"] == "drift"
    shadow.build_index(manifest, index, Contract())
    assert read_index(index) == before
    data = json.loads(manifest.read_text())
    data["created_utc"] = "2026-11-30T12:00:00Z"
    manifest.write_text(json.dumps(data))
    shadow.build_index(manifest, index, Contract())
    assert read_index(index) == before


@pytest.mark.parametrize(
    "stage,expected",
    [
        ("before_commit", (0, 0, 0, 0)),
        ("after_commit", (2, 6, 16, 1)),
    ],
)
def test_first_capture_abrupt_exit_and_resume(tmp_path, stage, expected):
    manifest = make_manifest(tmp_path, "1")
    index = tmp_path / "index.db"
    child_code = """
import os, sys
from pathlib import Path
from studio_review.collical_voice_shadow import build_index
class Contract:
    REGISTRY = {"metrics": {"voice.f0":{"unit":"Hz"}, "voice.loudness":{"unit":"LUFS"}, "voice.active_rms":{"unit":"dBFS"}}}
    def validate_event(self, event): return []
def fail(stage):
    if stage == sys.argv[3]: os._exit(77)
build_index(Path(sys.argv[1]), Path(sys.argv[2]), Contract(), fail)
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", child_code, str(manifest), str(index), stage],
        cwd=Path(__file__).resolve().parent.parent,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 77, result.stderr
    assert tuple(len(v) for v in read_index(index).values()) == expected
    shadow.build_index(manifest, index, Contract())
    assert tuple(len(v) for v in read_index(index).values()) == (2, 6, 16, 1)


def test_wrong_register_owner_and_tampered_snapshot_fail(tmp_path):
    manifest = make_manifest(tmp_path, "1")
    source = manifest.parent / "voice.db"
    with closing(sqlite3.connect(source)) as con, con:
        con.execute("UPDATE register SET slug='other' WHERE register_id='person:one'")
    with pytest.raises(ValueError, match="snapshot_hash_mismatch"):
        shadow.build_index(manifest, tmp_path / "bad.db", Contract())
    data = json.loads(manifest.read_text())
    data["entries"][0]["sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="invalid register assignment"):
        shadow.build_index(manifest, tmp_path / "bad.db", Contract())


def test_conflicting_event_stops_and_preserves_checkpoint(tmp_path):
    manifest = make_manifest(tmp_path, "1")
    index = tmp_path / "index.db"
    shadow.build_index(manifest, index, Contract())
    with closing(sqlite3.connect(index)) as con, con:
        con.execute(
            "UPDATE event SET payload='changed' WHERE event_id=(SELECT min(event_id) FROM event)"
        )
    before = read_index(index)
    with pytest.raises(ValueError, match="event_id_conflict"):
        shadow.build_index(manifest, index, Contract())
    assert read_index(index) == before


def test_replay_revalidates_stored_timestamp(tmp_path):
    manifest = make_manifest(tmp_path, "1")
    index = tmp_path / "index.db"
    shadow.build_index(manifest, index, Contract())
    with closing(sqlite3.connect(index)) as con, con:
        event_id, payload = con.execute("SELECT event_id,payload FROM event LIMIT 1").fetchone()
        event = json.loads(payload)
        event["observed_at"] = "invalid"
        con.execute("UPDATE event SET payload=? WHERE event_id=?", (json.dumps(event, sort_keys=True, separators=(",", ":")), event_id))
    before = read_index(index)
    with pytest.raises(ValueError, match="event_id_conflict"):
        shadow.build_index(manifest, index, Contract())
    assert read_index(index) == before


def test_hardlinked_source_cannot_be_used_as_index(tmp_path):
    manifest = make_manifest(tmp_path, "1")
    source = manifest.parent / "voice.db"
    alias = tmp_path / "alias.db"
    try:
        os.link(source, alias)
    except OSError as exc:
        pytest.skip(f"hard links unavailable: {exc}")
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="index must not overwrite"):
        shadow.build_index(manifest, alias, Contract())
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_unlinked_voice_slug_is_explicitly_namespaced(tmp_path):
    manifest = make_manifest(tmp_path, "1")
    source = manifest.parent / "voice.db"
    with closing(sqlite3.connect(source)) as con, con:
        con.execute("DELETE FROM atlas_profile_link")
    data = json.loads(manifest.read_text())
    data["entries"][0]["sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(data))
    index = tmp_path / "index.db"
    shadow.build_index(manifest, index, Contract())
    records = [json.loads(row[1]) for row in read_index(index)["event"]]
    assert all(row["slug"] == "person" for row in records)
    assert all(row["slug_namespace"] == "voice_vault" for row in records)
    assert all(row["atlas_slug"] is None for row in records)


def test_orphan_metric_and_missing_source_stop_capture(tmp_path):
    manifest = make_manifest(tmp_path, "1")
    source = manifest.parent / "voice.db"
    with closing(sqlite3.connect(source)) as con, con:
        con.execute(
            "INSERT INTO metric VALUES (?, 100, -10, -12, 'librosa', '2026-11-29T00:00:00Z')",
            ("f" * 64,),
        )
    data = json.loads(manifest.read_text())
    data["entries"][0]["sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="orphan metric"):
        shadow.build_index(manifest, tmp_path / "orphan.db", Contract())
    data["entries"][0]["status"] = "missing"
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="source_missing"):
        shadow.build_index(manifest, tmp_path / "missing.db", Contract())
