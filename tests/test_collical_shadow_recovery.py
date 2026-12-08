"""Exercise recovery from an unavailable disposable shadow index."""

import hashlib
import sqlite3
from contextlib import closing

import pytest

from studio_review import collical_calibration_shadow as calibration
from tests.collical_fixtures import Contract, make_manifest


def test_locked_index_recovers_captured_snapshot_once(tmp_path):
    first = make_manifest(tmp_path, "first")
    late = make_manifest(tmp_path, "late")
    index = tmp_path / "shadow.db"
    calibration.build_index(first, index, Contract())
    source = late.parent / "calibration.db"
    original_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    with closing(sqlite3.connect(index)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            calibration.build_index(late, index, Contract())
        lock.rollback()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original_hash
    with closing(sqlite3.connect(index)) as con:
        assert con.execute("SELECT COUNT(*) FROM checkpoint").fetchone() == (1,)
    calibration.build_index(late, index, Contract())
    with closing(sqlite3.connect(index)) as con:
        before = con.execute("SELECT event_id,payload FROM event ORDER BY event_id").fetchall()
        assert con.execute("SELECT COUNT(*) FROM checkpoint").fetchone() == (2,)
    calibration.build_index(late, index, Contract())
    with closing(sqlite3.connect(index)) as con:
        assert con.execute("SELECT event_id,payload FROM event ORDER BY event_id").fetchall() == before
        assert len(before) == 4
