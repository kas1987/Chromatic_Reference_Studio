from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from studio_review import collical_calibration_shadow as calibration
from studio_review import collical_shadow_delivery as delivery
from tests.collical_fixtures import Contract, make_manifest


@pytest.fixture
def setup(tmp_path):
    manifest = make_manifest(tmp_path, "source")
    derived = tmp_path / "derived.db"
    calibration.build_index(manifest, derived, Contract())
    with closing(sqlite3.connect(derived)) as con:
        events = [json.loads(r[0]) for r in con.execute("SELECT payload FROM event")]
    event = next(e for e in events if e["metrics"].get("calibration.drop"))
    capture = tmp_path / "capture.db"
    index = tmp_path / "delivery-index.db"
    delivery.initialize(capture, "capture")
    delivery.initialize(index, "index")
    return capture, index, event, derived


def count(path, sql):
    with closing(sqlite3.connect(path)) as con:
        return con.execute(sql).fetchone()[0]


def test_outage_capture_hold_and_recovery(setup):
    capture, index, event, derived = setup
    called = []
    decision = lambda events: called.append(events[0]["event_id"]) or "approved"
    with closing(sqlite3.connect(index)) as locked:
        locked.execute("BEGIN EXCLUSIVE")
        assert delivery.capture_shadow_index(capture, derived, Contract()) == 2
        assert delivery.capture_shadow_index(capture, derived, Contract()) == 2
        assert count(capture, "SELECT COUNT(*) FROM event") == 2
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            delivery.deliver(capture, index, Contract())
        assert (
            delivery.decide(capture, index, [event["event_id"]], Contract(), decision)[
                "state"
            ]
            == "hold"
        )
        assert called == []
        locked.rollback()
    assert delivery.deliver(capture, index, Contract()) == 2
    assert delivery.deliver(capture, index, Contract()) == 0
    assert delivery.decide(
        capture, index, [event["event_id"]], Contract(), decision
    ) == {"state": "decided", "result": "approved"}
    assert called == [event["event_id"]]
    assert count(index, "SELECT COUNT(*) FROM event") == 2


@pytest.mark.parametrize(
    "stage,index_count", [("before_index_commit", 0), ("after_index_commit", 1)]
)
def test_process_death_before_or_after_commit(setup, stage, index_count):
    capture, index, event, _ = setup
    delivery.capture(capture, event, Contract())
    code = """
import os, sys
from pathlib import Path
from studio_review.collical_shadow_delivery import deliver
from tests.collical_fixtures import Contract
def exit_at(stage):
    if stage == sys.argv[3]: os._exit(77)
deliver(Path(sys.argv[1]), Path(sys.argv[2]), Contract(), exit_at)
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", code, str(capture), str(index), stage],
        cwd=Path(__file__).resolve().parent.parent,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 77, result.stderr
    assert count(index, "SELECT COUNT(*) FROM event") == index_count
    assert count(capture, "SELECT COUNT(*) FROM event WHERE delivered=0") == 1
    assert (
        delivery.decide(
            capture, index, [event["event_id"]], Contract(), lambda _: True
        )["state"]
        == "hold"
    )
    assert delivery.deliver(capture, index, Contract()) == 1
    assert delivery.deliver(capture, index, Contract()) == 0
    assert count(index, "SELECT COUNT(*) FROM event") == 1


def test_missing_unreliable_superseded_and_conflicts_fail_closed(setup):
    capture, index, event, _ = setup
    called = []
    callback = lambda value: called.append(value)
    assert delivery.decide(capture, index, [], Contract(), callback)["state"] == "hold"
    delivery.capture(capture, event, Contract())
    changed = json.loads(json.dumps(event))
    changed["metrics"]["calibration.drop"]["value"] = 0.9
    with pytest.raises(ValueError, match="event_id_conflict"):
        delivery.capture(capture, changed, Contract())
    delivery.deliver(capture, index, Contract())
    assert (
        delivery.decide(capture, index, ["missing"], Contract(), callback)["state"]
        == "hold"
    )
    corrected = json.loads(json.dumps(changed))
    corrected["event_id"] = "late-correction"
    corrected["provenance"]["supersedes_id"] = event["event_id"]
    corrected["metrics"]["calibration.drop"]["reliable"] = False
    delivery.capture(capture, corrected, Contract())
    assert (
        delivery.decide(capture, index, [event["event_id"]], Contract(), callback)[
            "reason"
        ]
        == "delivery_pending"
    )
    delivery.deliver(capture, index, Contract())
    assert (
        delivery.decide(capture, index, [event["event_id"]], Contract(), callback)[
            "reason"
        ]
        == "superseded_evidence"
    )
    assert (
        delivery.decide(capture, index, [corrected["event_id"]], Contract(), callback)[
            "reason"
        ]
        == "evidence_unreliable"
    )
    assert called == []


def test_existing_source_cannot_be_initialized(tmp_path):
    source = tmp_path / "source.db"
    source.write_bytes(b"source data")
    with pytest.raises(FileExistsError):
        delivery.initialize(source, "capture")
    assert source.read_bytes() == b"source data"


@pytest.mark.parametrize(
    "stage,expected", [("before_capture_commit", 0), ("after_capture_commit", 1)]
)
def test_capture_process_death_and_retry(setup, tmp_path, stage, expected):
    capture, _, event, _ = setup
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(event), encoding="utf-8")
    code = """
import json, os, sys
from pathlib import Path
from studio_review.collical_shadow_delivery import capture_batch
from tests.collical_fixtures import Contract
def exit_at(stage):
    if stage == sys.argv[3]: os._exit(77)
capture_batch(Path(sys.argv[1]), [json.loads(Path(sys.argv[2]).read_text())], Contract(), exit_at)
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", code, str(capture), str(event_path), stage],
        cwd=Path(__file__).resolve().parent.parent,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 77, result.stderr
    assert count(capture, "SELECT COUNT(*) FROM event") == expected
    delivery.capture(capture, event, Contract())
    assert count(capture, "SELECT COUNT(*) FROM event") == 1


def test_batch_conflict_rolls_back_and_preserves_pending(setup):
    capture, _, event, _ = setup
    delivery.capture(capture, event, Contract())
    new = json.loads(json.dumps(event))
    new["event_id"] = "new-event"
    conflict = json.loads(json.dumps(event))
    conflict["metrics"]["calibration.drop"]["value"] = 0.9
    with pytest.raises(ValueError, match="event_id_conflict"):
        delivery.capture_batch(capture, [new, conflict], Contract())
    assert count(capture, "SELECT COUNT(*) FROM event WHERE delivered=0") == 1


def test_unavailable_or_conflicting_index_holds_after_ack(setup):
    capture, index, event, _ = setup
    delivery.capture(capture, event, Contract())
    delivery.deliver(capture, index, Contract())
    called = []
    with closing(sqlite3.connect(index)) as con:
        con.execute("UPDATE event SET payload='{}'")
        con.commit()
    assert (
        delivery.decide(
            capture, index, [event["event_id"]], Contract(), lambda _: called.append(1)
        )["state"]
        == "hold"
    )
    with closing(sqlite3.connect(index)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        assert (
            delivery.decide(
                capture,
                index,
                [event["event_id"]],
                Contract(),
                lambda _: called.append(1),
            )["state"]
            == "hold"
        )
        lock.rollback()
    assert called == []


def test_acknowledged_capture_rebuilds_lost_index(setup, tmp_path):
    capture, index, event, _ = setup
    delivery.capture(capture, event, Contract())
    delivery.deliver(capture, index, Contract())
    replacement = tmp_path / "replacement.db"
    delivery.initialize(replacement, "index")
    assert (
        delivery.decide(
            capture, replacement, [event["event_id"]], Contract(), lambda _: True
        )["state"]
        == "hold"
    )
    assert delivery.deliver(capture, replacement, Contract()) == 1
    assert delivery.deliver(capture, replacement, Contract()) == 0
    assert (
        delivery.decide(
            capture, replacement, [event["event_id"]], Contract(), lambda _: True
        )["state"]
        == "decided"
    )
    assert count(replacement, "SELECT COUNT(*) FROM event") == 1


def test_unknown_index_event_stops_delivery_and_decisions(setup):
    capture, index, event, _ = setup
    delivery.capture(capture, event, Contract())
    delivery.deliver(capture, index, Contract())
    with closing(sqlite3.connect(index)) as con:
        con.execute("INSERT INTO event(id,payload) VALUES ('unknown','{}')")
        con.commit()
    assert (
        delivery.decide(
            capture, index, [event["event_id"]], Contract(), lambda _: True
        )["reason"]
        == "index_capture_mismatch"
    )
    with pytest.raises(ValueError, match="index_has_uncaptured_events"):
        delivery.deliver(capture, index, Contract())


def test_index_write_is_excluded_during_decision(setup):
    capture, index, event, _ = setup
    delivery.capture(capture, event, Contract())
    delivery.deliver(capture, index, Contract())

    def evaluate(_):
        with (
            closing(sqlite3.connect(index, timeout=0.1)) as writer,
            pytest.raises(sqlite3.OperationalError, match="locked"),
        ):
            writer.execute("BEGIN IMMEDIATE")
        return "allowed"

    assert delivery.decide(
        capture, index, [event["event_id"]], Contract(), evaluate
    ) == {"state": "decided", "result": "allowed"}
