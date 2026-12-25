"""Offline shadow delivery and an evidence-gated decision boundary.

Only explicitly initialized, Library-owned disposable stores are writable.
The caller supplies the exact required event IDs and the domain decision function.
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import uuid
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def initialize(path: Path, kind: str) -> None:
    if kind not in {"capture", "index"}:
        raise ValueError("invalid store kind")
    # Never initialize or overwrite an existing file, including a source alias.
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    with closing(sqlite3.connect(path)) as con:
        con.execute("PRAGMA synchronous=FULL")
        con.execute("CREATE TABLE owner(kind TEXT NOT NULL)")
        con.execute("INSERT INTO owner VALUES (?)", ("collical-shadow-" + kind,))
        if kind == "capture":
            con.execute(
                "CREATE TABLE event(id TEXT PRIMARY KEY, payload TEXT NOT NULL, delivered INTEGER NOT NULL CHECK(delivered IN (0,1)))"
            )
        else:
            con.execute(
                "CREATE TABLE event("
                "seq INTEGER PRIMARY KEY AUTOINCREMENT, "
                "id TEXT NOT NULL UNIQUE, payload TEXT NOT NULL)"
            )
            con.execute(
                "CREATE TABLE read_generation(generation TEXT NOT NULL, cursor_key TEXT NOT NULL)"
            )
            con.execute(
                "INSERT INTO read_generation VALUES (?,?)",
                (uuid.uuid4().hex, secrets.token_hex(32)),
            )
            con.execute(
                "CREATE TABLE collector_health("
                "id INTEGER PRIMARY KEY CHECK(id=1), "
                "status TEXT NOT NULL, "
                "available INTEGER NOT NULL CHECK(available IN (0,1)), "
                "reason TEXT, "
                "last_sync_utc TEXT, "
                "high_water_seq INTEGER NOT NULL, "
                "committed_events INTEGER NOT NULL, "
                "source_revisions_json TEXT NOT NULL)"
            )
            con.execute(
                "INSERT INTO collector_health VALUES "
                "(1, 'unavailable', 0, 'collector_not_synced', NULL, 0, 0, '[]')"
            )
        con.commit()


def _connect(path: Path, kind: str) -> sqlite3.Connection:
    con = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=0.2)
    try:
        con.execute("PRAGMA synchronous=FULL")
        if con.execute("SELECT kind FROM owner").fetchall() != [
            ("collical-shadow-" + kind,)
        ]:
            raise ValueError("unrecognized shadow store")
        return con
    except BaseException:
        con.close()
        raise


def _payload(event: dict, contract: Any) -> str:
    errors = contract.validate_event(event)
    if errors:
        raise ValueError(f"invalid event: {errors}")
    # The shadow slice has no authorized human receipt verifier.
    if event["confidence_tier"] == "locked_human":
        raise ValueError("human receipt verification unavailable")
    return json.dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False)


def capture_batch(
    path: Path,
    events: list[dict],
    contract: Any,
    on_stage: Callable[[str], None] | None = None,
) -> None:
    prepared = [(event["event_id"], _payload(event, contract)) for event in events]
    with closing(_connect(path, "capture")) as con:
        con.execute("BEGIN IMMEDIATE")
        for event_id, payload in prepared:
            old = con.execute(
                "SELECT payload FROM event WHERE id=?", (event_id,)
            ).fetchone()
            if old is not None and old[0] != payload:
                raise ValueError("event_id_conflict")
            con.execute(
                "INSERT OR IGNORE INTO event VALUES (?, ?, 0)", (event_id, payload)
            )
        if on_stage:
            on_stage("before_capture_commit")
        con.commit()
        if on_stage:
            on_stage("after_capture_commit")


def capture(path: Path, event: dict, contract: Any) -> None:
    capture_batch(path, [event], contract)


def capture_shadow_index(path: Path, source_index: Path, contract: Any) -> int:
    """Durably capture the complete committed event set from a shadow adapter."""
    with closing(
        sqlite3.connect(source_index.resolve().as_uri() + "?mode=ro", uri=True)
    ) as con:
        con.execute("BEGIN")
        owner = con.execute("SELECT kind FROM shadow_metadata").fetchall()
        if owner not in (
            [("collical-gallery-v1",)],
            [("collical-calibration-v1",)],
            [("collical-voice-v1",)],
        ):
            raise ValueError("unrecognized adapter index")
        records = con.execute(
            "SELECT event_id,payload FROM event ORDER BY event_id"
        ).fetchall()
        events = []
        for event_id, payload in records:
            event = json.loads(payload)
            if event.get("event_id") != event_id:
                raise ValueError("adapter event identity mismatch")
            events.append(event)
        capture_batch(path, events, contract)
    return len(events)


def deliver(
    capture_path: Path,
    index_path: Path,
    contract: Any,
    on_stage: Callable[[str], None] | None = None,
) -> int:
    """Commit index before acknowledging capture; retries must be idempotent."""
    with closing(_connect(capture_path, "capture")) as source:
        captured = source.execute(
            "SELECT id,payload,delivered FROM event ORDER BY id"
        ).fetchall()
    pending = [(event_id, payload) for event_id, payload, done in captured if not done]
    restored = set()
    with closing(_connect(index_path, "index")) as index:
        index.execute("BEGIN IMMEDIATE")
        captured_ids = {event_id for event_id, _, _ in captured}
        if any(
            event_id not in captured_ids
            for (event_id,) in index.execute("SELECT id FROM event")
        ):
            raise ValueError("index_has_uncaptured_events")
        for event_id, payload, _ in captured:
            event = json.loads(payload)
            if (
                event_id != event.get("event_id")
                or _payload(event, contract) != payload
            ):
                raise ValueError("invalid captured event")
            old = index.execute(
                "SELECT payload FROM event WHERE id=?", (event_id,)
            ).fetchone()
            if old is not None and old[0] != payload:
                raise ValueError("event_id_conflict")
            if old is None:
                restored.add(event_id)
                index.execute(
                    "INSERT INTO event(id,payload) VALUES (?,?)",
                    (event_id, payload),
                )
        if not index.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collector_health'"
        ).fetchone():
            raise ValueError("index_missing_collector_health")
        seq_row = index.execute("SELECT coalesce(max(seq),0), count(*) FROM event").fetchone()
        high_water_seq, committed_events = int(seq_row[0]), int(seq_row[1])
        revisions = sorted(
            {
                json.loads(payload)["provenance"]["source_evidence"]
                for (payload,) in index.execute("SELECT payload FROM event")
            }
        )
        index.execute(
            "UPDATE collector_health SET status='available', available=1, reason=NULL, "
            "last_sync_utc=?, high_water_seq=?, committed_events=?, source_revisions_json=? "
            "WHERE id=1",
            (
                datetime.now(UTC).isoformat(),
                high_water_seq,
                committed_events,
                json.dumps(revisions),
            ),
        )
        if on_stage:
            on_stage("before_index_commit")
        index.commit()
    if on_stage:
        on_stage("after_index_commit")
    with closing(_connect(capture_path, "capture")) as source:
        source.execute("BEGIN IMMEDIATE")
        for event_id, payload in pending:
            result = source.execute(
                "UPDATE event SET delivered=1 WHERE id=? AND payload=?",
                (event_id, payload),
            )
            if result.rowcount != 1:
                raise ValueError("capture_changed_before_ack")
        source.commit()
    return len(restored | {event_id for event_id, _ in pending})


def decide(
    capture_path: Path,
    index_path: Path,
    required_ids: list[str],
    contract: Any,
    evaluate: Callable[[list[dict]], Any],
) -> dict:
    """Fail closed and call the decision function only with available reliable evidence."""
    if not required_ids or len(required_ids) != len(set(required_ids)):
        return {"state": "hold", "reason": "required_evidence_unspecified"}
    executing = False
    try:
        with closing(_connect(capture_path, "capture")) as source:
            source.execute("BEGIN IMMEDIATE")
            captured = source.execute(
                "SELECT id,payload,delivered FROM event"
            ).fetchall()
            if any(not delivered for _, _, delivered in captured):
                return {"state": "hold", "reason": "delivery_pending"}
            observations = {
                event_id: json.loads(payload) for event_id, payload, _ in captured
            }
            for event_id, event in observations.items():
                if event_id != event.get("event_id") or _payload(
                    event, contract
                ) != next(p for i, p, _ in captured if i == event_id):
                    return {"state": "hold", "reason": "invalid_capture"}
            superseded = {
                event["provenance"].get("supersedes_id")
                for event in observations.values()
            }
            if any(event_id in superseded for event_id in required_ids):
                return {"state": "hold", "reason": "superseded_evidence"}
            with closing(_connect(index_path, "index")) as index:
                # Keep the destination stable until the decision callback returns.
                index.execute("BEGIN IMMEDIATE")
                indexed = dict(index.execute("SELECT id,payload FROM event").fetchall())
                if indexed != {event_id: payload for event_id, payload, _ in captured}:
                    return {"state": "hold", "reason": "index_capture_mismatch"}
                events = []
                for event_id in required_ids:
                    event = observations.get(event_id)
                    if event is None or indexed.get(event_id) != _payload(
                        event, contract
                    ):
                        return {"state": "hold", "reason": "evidence_unavailable"}
                    if any(
                        metric.get("value") is None
                        or metric.get("reliable") is not True
                        for metric in event["metrics"].values()
                    ):
                        return {"state": "hold", "reason": "evidence_unreliable"}
                    events.append(event)
                # The capture lock prevents a concurrent capture between the check and callback.
                executing = True
                return {"state": "decided", "result": evaluate(events)}
    except (
        sqlite3.Error,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        json.JSONDecodeError,
    ):
        if executing:
            raise
        return {"state": "hold", "reason": "evidence_store_unavailable"}


def mark_collector_unavailable(index_path: Path, reason: str) -> None:
    """Record an explicit collector outage on the read index while preserving committed rows."""
    cleaned = str(reason or "").strip()
    if not cleaned:
        raise ValueError("unavailable reason required")
    with closing(_connect(index_path, "index")) as index:
        index.execute("BEGIN IMMEDIATE")
        if not index.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collector_health'"
        ).fetchone():
            raise ValueError("index_missing_collector_health")
        index.execute(
            "UPDATE collector_health SET status='unavailable', available=0, reason=? WHERE id=1",
            (cleaned,),
        )
        index.commit()
