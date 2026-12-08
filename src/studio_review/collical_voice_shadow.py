"""Capture Voice Vault register evidence in a disposable Collical index."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

from studio_review.collical_gallery_shadow import (
    _load_module,
    _open_snapshot,
    _snapshot,
)

METRICS = {
    "voice.f0": "f0_hz",
    "voice.loudness": "lufs",
    "voice.active_rms": "active_rms_dbfs",
}


def _identity(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True).encode()).hexdigest()


def _known_extractor(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    parts = value.split("+")
    return (
        parts[0] == "librosa"
        and len(parts) == len(set(parts))
        and set(parts) <= {"librosa", "opensmile", "dataspeech"}
    )


def _read_source(path: Path) -> tuple[list[dict], list[dict]]:
    with closing(_open_snapshot(path)) as con:
        con.row_factory = sqlite3.Row
        registers = [
            dict(row)
            for row in con.execute(
                "SELECT register_id,slug,label,f0_min_hz,f0_max_hz,lufs_min,lufs_max "
                "FROM register ORDER BY register_id"
            )
        ]
        clips = [
            dict(row)
            for row in con.execute(
                "SELECT c.sha256,c.slug,c.register_id,c.status,c.updated_at,"
                "m.sha256 AS metric_sha256,m.f0_hz,m.lufs,m.active_rms_dbfs,"
                "m.extractor,m.extracted_at,a.atlas_slug "
                "FROM clip c LEFT JOIN metric m ON m.sha256=c.sha256 "
                "LEFT JOIN atlas_profile_link a ON a.slug=c.slug ORDER BY c.sha256"
            )
        ]
        orphan_metrics = con.execute(
            "SELECT COUNT(*) FROM metric m LEFT JOIN clip c ON c.sha256=m.sha256 "
            "WHERE c.sha256 IS NULL"
        ).fetchone()[0]
    if orphan_metrics:
        raise ValueError("orphan metric records")
    by_register = {row["register_id"]: row for row in registers}
    if len(by_register) != len(registers) or any(
        not isinstance(key, str) or not key.strip() for key in by_register
    ):
        raise ValueError("invalid register identity")
    if len({row["sha256"] for row in clips}) != len(clips):
        raise ValueError("duplicate clip identity")
    for row in clips:
        if not isinstance(row["sha256"], str) or not re.fullmatch(
            r"[0-9a-fA-F]{64}", row["sha256"]
        ):
            raise ValueError("invalid clip sha256")
        if not isinstance(row["slug"], str) or not row["slug"].strip():
            raise ValueError("missing voice slug")
        if row["status"] not in {"candidate", "in_register", "drift", "rejected"}:
            raise ValueError("invalid clip status")
        register_id = row["register_id"]
        if register_id is not None:
            register = by_register.get(register_id)
            if register is None or register["slug"] != row["slug"]:
                raise ValueError("invalid register assignment")
        if row["status"] == "rejected":
            row["availability_reason"] = "rejected_clip"
        elif register_id is None:
            row["availability_reason"] = "register_unassigned"
        elif row["metric_sha256"] is None:
            row["availability_reason"] = "metric_record_missing"
        elif not _known_extractor(row["extractor"]):
            row["availability_reason"] = "extractor_unverified"
        else:
            row["availability_reason"] = None
    return registers, clips


def _event(snapshot: str, timestamp: str, row: dict, name: str, metric: dict) -> dict:
    return {
        "schema_version": 1,
        "event_id": "voice:"
        + _identity(snapshot, row["sha256"], row["register_id"], name),
        "producer": "voice_vault",
        "observed_at": timestamp,
        "run_id": None,
        "slug": row["slug"],
        "slug_namespace": "voice_vault",
        "atlas_slug": row["atlas_slug"],
        "cell_key": None,
        "register_id": row["register_id"],
        "source_record_id": row["sha256"],
        "stage": "audio.register",
        "metrics": {name: metric},
        "confidence_tier": "verified_cpu",
        "provenance": {
            "written_by": "collical_voice_shadow",
            "source_evidence": "sha256:" + snapshot,
            "supersedes_id": None,
        },
    }


def build_index(
    manifest_path: Path,
    index_path: Path,
    contract: Any,
    on_stage: Callable[[str], None] | None = None,
) -> dict[str, int]:
    manifest_path = manifest_path.resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = [entry for entry in manifest["entries"] if entry["name"] == "voice"]
    if len(entries) != 1:
        raise ValueError("voice manifest entry must be unique")
    entry = entries[0]
    source = _snapshot(manifest_path.parent, entry)
    destination = index_path.resolve()
    if destination.is_relative_to(manifest_path.parent) or any(
        destination == Path(e["source"]).resolve()
        for e in manifest["entries"]
        if e.get("source")
    ):
        raise ValueError("index must not overwrite a source or snapshot")
    if destination.exists():
        protected = [source]
        protected.extend(
            Path(e["source"]).resolve()
            for e in manifest["entries"]
            if e.get("source")
        )
        protected.extend(
            (manifest_path.parent / e["snapshot"]).resolve()
            for e in manifest["entries"]
            if e.get("snapshot")
        )
        for path in protected:
            try:
                if os.path.samefile(destination, path):
                    raise ValueError("index must not overwrite a source or snapshot")
            except FileNotFoundError:
                continue
    registers, clips = _read_source(source)
    events = []
    for row in clips:
        if row["register_id"] is None or row["status"] == "rejected":
            continue
        status_metric = {
            "value": row["status"],
            "confidence": "low",
            "reliable": False,
            "source": "voice_vault.status",
            "unit": "state",
            "reason": "source_confidence_not_recorded",
        }
        events.append(
            _event(
                entry["sha256"],
                manifest["created_utc"],
                row,
                "voice.register_status",
                status_metric,
            )
        )
        for name, column in METRICS.items():
            reason = row["availability_reason"]
            value = None if reason else row[column]
            if value is None and not reason:
                reason = "not_measured"
            metric = {
                "value": value,
                "confidence": "abstained" if reason else "low",
                "reliable": False,
                "source": row["extractor"] or "voice_vault",
                "unit": contract.REGISTRY["metrics"][name]["unit"],
                "reason": reason or "source_confidence_not_recorded",
            }
            events.append(
                _event(entry["sha256"], manifest["created_utc"], row, name, metric)
            )
    for event in events:
        errors = contract.validate_event(event)
        if errors:
            raise ValueError(f"event validation failed: {errors}")
    _snapshot(manifest_path.parent, entry)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    existed = index_path.exists()
    with closing(sqlite3.connect(index_path)) as con:
        try:
            con.execute("BEGIN IMMEDIATE")
            tables = {
                r[0]
                for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            expected = {"shadow_metadata", "register", "clip", "event", "checkpoint"}
            if existed or tables:
                if tables != expected or con.execute(
                    "SELECT kind FROM shadow_metadata"
                ).fetchall() != [("collical-voice-v1",)]:
                    raise ValueError("existing index is not a voice shadow index")
            else:
                con.execute("CREATE TABLE shadow_metadata(kind TEXT NOT NULL)")
                con.execute("INSERT INTO shadow_metadata VALUES ('collical-voice-v1')")
                con.execute(
                    "CREATE TABLE register(snapshot TEXT NOT NULL,register_id TEXT NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(snapshot,register_id))"
                )
                con.execute(
                    "CREATE TABLE clip(snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(snapshot,sha256))"
                )
                con.execute(
                    "CREATE TABLE event(event_id TEXT PRIMARY KEY,payload TEXT NOT NULL)"
                )
                con.execute(
                    "CREATE TABLE checkpoint(snapshot TEXT PRIMARY KEY,register_count INTEGER NOT NULL,clip_count INTEGER NOT NULL,event_count INTEGER NOT NULL)"
                )
                con.commit()
                con.execute("BEGIN IMMEDIATE")
            for table, records, key in (
                ("register", registers, "register_id"),
                ("clip", clips, "sha256"),
            ):
                for record in records:
                    payload = json.dumps(
                        record, sort_keys=True, separators=(",", ":"), allow_nan=False
                    )
                    old = con.execute(
                        f"SELECT payload FROM {table} WHERE snapshot=? AND {key}=?",
                        (entry["sha256"], record[key]),
                    ).fetchone()
                    if old is not None and old[0] != payload:
                        raise ValueError("source_record_conflict")
                    con.execute(
                        f"INSERT OR IGNORE INTO {table} VALUES (?, ?, ?)",
                        (entry["sha256"], record[key], payload),
                    )
            for event in events:
                old = con.execute(
                    "SELECT payload FROM event WHERE event_id=?", (event["event_id"],)
                ).fetchone()
                if old is not None:
                    try:
                        event["observed_at"] = json.loads(old[0])["observed_at"]
                    except (ValueError, KeyError, TypeError) as exc:
                        raise ValueError("event_id_conflict") from exc
                    if contract.validate_event(event):
                        raise ValueError("event_id_conflict")
                payload = json.dumps(
                    event, sort_keys=True, separators=(",", ":"), allow_nan=False
                )
                if old is not None and old[0] != payload:
                    raise ValueError("event_id_conflict")
                con.execute(
                    "INSERT OR IGNORE INTO event VALUES (?, ?)",
                    (event["event_id"], payload),
                )
            counts = (entry["sha256"], len(registers), len(clips), len(events))
            old = con.execute(
                "SELECT snapshot,register_count,clip_count,event_count FROM checkpoint WHERE snapshot=?",
                (entry["sha256"],),
            ).fetchone()
            if old is not None and old != counts:
                raise ValueError("checkpoint_conflict")
            con.execute("INSERT OR IGNORE INTO checkpoint VALUES (?, ?, ?, ?)", counts)
            if on_stage:
                on_stage("before_commit")
            con.commit()
            if on_stage:
                on_stage("after_commit")
        except BaseException:
            con.rollback()
            raise
    return {
        "registers": len(registers),
        "clips": len(clips),
        "events": len(events),
        "unassigned": sum(row["register_id"] is None for row in clips),
        "rejected": sum(row["status"] == "rejected" for row in clips),
        "missing_metrics": sum(row["metric_sha256"] is None for row in clips),
        "unverified_extractors": sum(
            row["metric_sha256"] is not None and not _known_extractor(row["extractor"])
            for row in clips
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--index", required=True, type=Path)
    parser.add_argument("--contract", required=True, type=Path)
    args = parser.parse_args()
    contract = _load_module(args.contract, "collical_voice_contract")
    print(json.dumps(build_index(args.manifest, args.index, contract), indent=2))


if __name__ == "__main__":
    main()
