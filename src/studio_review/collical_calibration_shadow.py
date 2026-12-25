"""Capture a pinned calibration snapshot in a disposable Collical index."""

from __future__ import annotations

import argparse
import hashlib
import json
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
    "upper_slope_deg": "calibration.upper_slope",
    "drop": "calibration.drop",
    "lower_curve": "calibration.lower_curve",
    "asymmetry": "calibration.asymmetry",
    "chest_to_lower": "calibration.chest_to_lower",
    "texture": "calibration.texture",
    "texture_norm": "calibration.texture_norm",
    "specular_ratio": "calibration.specular_ratio",
    "nipples_found": "calibration.nipples_found",
}


def _identity(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True).encode()).hexdigest()


def _source_records(
    path: Path,
) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    with closing(_open_snapshot(path)) as con:
        con.row_factory = sqlite3.Row
        runs = [
            dict(row)
            for row in con.execute(
                "SELECT run_id, cohort_slug, executed_at FROM cui_execution_run ORDER BY run_id"
            )
        ]
        stills = [
            dict(row)
            for row in con.execute(
                "SELECT still_id, run_id, cell_key, camera, resolved_view, review_status "
                "FROM cui_generated_still ORDER BY still_id"
            )
        ]
        metrics = [
            dict(row)
            for row in con.execute(
                "SELECT still_id, metric_name, metric_value, confidence, reliable, "
                "extractor_source, abstain_reason FROM still_calibration_metric "
                "ORDER BY still_id, metric_name"
            )
        ]
        aggregates = [
            dict(row)
            for row in con.execute(
                "SELECT corr_id, computed_at, checkpoint_name, cell_key, var_x, var_y, "
                "n_reliable_pairs, pearson_r, spearman_rho, regression_slope, p_value, "
                "realism_alignment_verdict FROM cell_correlation_matrix ORDER BY corr_id"
            )
        ]
    run_map = {row["run_id"]: row for row in runs}
    still_map = {row["still_id"]: row for row in stills}
    if len(run_map) != len(runs) or len(still_map) != len(stills):
        raise ValueError("duplicate source identity")
    for row in stills:
        run = run_map.get(row["run_id"])
        if not run or not all(
            isinstance(row[k], str) and row[k].strip()
            for k in ("still_id", "run_id", "cell_key")
        ):
            raise ValueError("invalid still identity or missing run")
        if not isinstance(run["cohort_slug"], str) or not run["cohort_slug"].strip():
            raise ValueError("missing cohort slug")
        row["slug"] = run["cohort_slug"]
        if row["camera"] in {"side", "rear-side"} and row["resolved_view"] not in {
            "one_breast",
            "abstained",
        }:
            raise ValueError("side view must be one_breast or abstained")
    metric_keys = [(row["still_id"], row["metric_name"]) for row in metrics]
    if len(metric_keys) != len(set(metric_keys)):
        raise ValueError("duplicate metric identity")
    aggregate_ids = [row["corr_id"] for row in aggregates]
    if len(aggregate_ids) != len(set(aggregate_ids)) or any(
        not isinstance(key, str) or not key for key in aggregate_ids
    ):
        raise ValueError("invalid aggregate identity")
    for row in metrics:
        if row["still_id"] not in still_map:
            raise ValueError("metric references missing still")
        if (
            row["metric_name"] == "asymmetry"
            and still_map[row["still_id"]]["camera"] in {"side", "rear-side"}
            and (
                row["confidence"] != "abstained"
                or row["metric_value"] is not None
                or row["reliable"] != 0
            )
        ):
            raise ValueError("side-view asymmetry must abstain")
        if row["metric_name"] not in METRICS:
            raise ValueError("unregistered calibration metric")
        if row["extractor_source"] not in {"cpu_geometry", "cpu_optics", "abstained"}:
            raise ValueError("unverified metric source")
        if row["reliable"] not in (0, 1):
            raise ValueError("invalid reliability")
    return runs, stills, metrics, aggregates


def build_index(
    manifest_path: Path,
    index_path: Path,
    contract: Any,
    on_stage: Callable[[str], None] | None = None,
    supersedes_snapshot: str | None = None,
) -> dict[str, int]:
    """Capture one immutable source revision; checkpoint and events commit together."""
    manifest_path = manifest_path.resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = [e for e in manifest["entries"] if e["name"] == "calibration"]
    if len(entries) != 1:
        raise ValueError("calibration manifest entry must be unique")
    entry = entries[0]
    source = _snapshot(manifest_path.parent, entry)
    destination = index_path.resolve()
    if destination.is_relative_to(manifest_path.parent) or any(
        destination == Path(e["source"]).resolve()
        for e in manifest["entries"]
        if e.get("source")
    ):
        raise ValueError("index must not overwrite a source or snapshot")
    runs, stills, metrics, aggregates = _source_records(source)
    still_by_id = {row["still_id"]: row for row in stills}
    events = []
    for row in metrics:
        still = still_by_id[row["still_id"]]
        metric_name = METRICS[row["metric_name"]]
        rule = contract.REGISTRY["metrics"][metric_name]
        if row["confidence"] == "abstained" and (
            row["metric_value"] is not None or row["reliable"] != 0
        ):
            raise ValueError("invalid abstention")
        if row["metric_value"] is None and row["confidence"] != "abstained":
            raise ValueError("missing value without abstention")
        metric = {
            "value": row["metric_value"],
            "confidence": row["confidence"],
            "reliable": bool(row["reliable"]),
            "source": row["extractor_source"],
            "unit": rule["unit"],
        }
        if row["abstain_reason"]:
            metric["reason"] = row["abstain_reason"]
        event = {
            "schema_version": 1,
            "event_id": "calibration:"
            + _identity(
                entry["sha256"],
                row["still_id"],
                row["metric_name"],
            ),
            "producer": "calibration",
            "observed_at": manifest["created_utc"],
            "run_id": still["run_id"],
            "slug": still["slug"],
            "cell_key": "calibration:" + still["cell_key"],
            "source_record_id": still["still_id"],
            "stage": "image.calibration",
            "metrics": {metric_name: metric},
            "confidence_tier": "verified_cpu",
            "provenance": {
                "written_by": "collical_calibration_shadow",
                "source_evidence": "sha256:" + entry["sha256"],
                "supersedes_id": None,
            },
        }
        violations = contract.validate_event(event)
        if violations:
            raise ValueError(f"event validation failed: {violations}")
        events.append(event)
    _snapshot(manifest_path.parent, entry)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    existed = index_path.exists()
    with closing(sqlite3.connect(index_path)) as con:
        try:
            con.execute("BEGIN IMMEDIATE")
            tables = {
                row[0]
                for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            expected = {
                "shadow_metadata",
                "event",
                "event_source",
                "run",
                "still",
                "aggregate",
                "checkpoint",
            }
            if existed or tables:
                if tables != expected or con.execute(
                    "SELECT kind FROM shadow_metadata"
                ).fetchall() != [("collical-calibration-v1",)]:
                    raise ValueError("existing index is not a calibration shadow index")
            else:
                con.execute("CREATE TABLE shadow_metadata (kind TEXT NOT NULL)")
                con.execute(
                    "INSERT INTO shadow_metadata VALUES ('collical-calibration-v1')"
                )
                con.execute(
                    "CREATE TABLE event (event_id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
                )
                con.execute(
                    "CREATE TABLE run (snapshot TEXT NOT NULL, run_id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(snapshot, run_id))"
                )
                con.execute(
                    "CREATE TABLE event_source (snapshot TEXT NOT NULL, still_id TEXT NOT NULL, metric_name TEXT NOT NULL, event_id TEXT NOT NULL, PRIMARY KEY(snapshot, still_id, metric_name))"
                )
                con.execute(
                    "CREATE TABLE still (snapshot TEXT NOT NULL, still_id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(snapshot, still_id))"
                )
                con.execute(
                    "CREATE TABLE aggregate (snapshot TEXT NOT NULL, corr_id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(snapshot, corr_id))"
                )
                con.execute(
                    "CREATE TABLE checkpoint (snapshot TEXT PRIMARY KEY, event_count INTEGER NOT NULL, still_count INTEGER NOT NULL, aggregate_count INTEGER NOT NULL)"
                )
                # Commit ownership metadata before the capture transaction so a
                # first-run interruption can safely resume into this index.
                con.commit()
                con.execute("BEGIN IMMEDIATE")
            if supersedes_snapshot:
                if supersedes_snapshot == entry["sha256"]:
                    raise ValueError("snapshot cannot supersede itself")
                if not con.execute(
                    "SELECT 1 FROM checkpoint WHERE snapshot=?", (supersedes_snapshot,)
                ).fetchone():
                    raise ValueError("prior snapshot is not indexed")
            for table, records, key in (
                ("run", runs, "run_id"),
                ("still", stills, "still_id"),
                ("aggregate", aggregates, "corr_id"),
            ):
                for record in records:
                    payload = json.dumps(
                        record, sort_keys=True, separators=(",", ":"), allow_nan=False
                    )
                    existing = con.execute(
                        f"SELECT payload FROM {table} WHERE snapshot=? AND {key}=?",
                        (entry["sha256"], record[key]),
                    ).fetchone()
                    if existing is not None and existing[0] != payload:
                        raise ValueError("source_record_conflict")
                    con.execute(
                        f"INSERT OR IGNORE INTO {table} VALUES (?, ?, ?)",
                        (entry["sha256"], record[key], payload),
                    )
            for event, source_metric in zip(events, metrics, strict=True):
                if supersedes_snapshot:
                    prior = con.execute(
                        "SELECT event_id FROM event_source WHERE snapshot=? AND still_id=? AND metric_name=?",
                        (
                            supersedes_snapshot,
                            source_metric["still_id"],
                            source_metric["metric_name"],
                        ),
                    ).fetchone()
                    if prior:
                        prior_row = con.execute(
                            "SELECT payload FROM event WHERE event_id=?", (prior[0],)
                        ).fetchone()
                        if prior_row is None:
                            raise ValueError("prior event is missing")
                        prior_event = json.loads(prior_row[0])
                        if any(
                            prior_event.get(field) != event[field]
                            for field in (
                                "run_id",
                                "slug",
                                "cell_key",
                                "source_record_id",
                            )
                        ):
                            raise ValueError("correction scope mismatch")
                        event["provenance"]["supersedes_id"] = prior[0]
                existing = con.execute(
                    "SELECT payload FROM event WHERE event_id=?", (event["event_id"],)
                ).fetchone()
                if existing is not None:
                    try:
                        event["observed_at"] = json.loads(existing[0])["observed_at"]
                    except (ValueError, KeyError, TypeError) as exc:
                        raise ValueError("event_id_conflict") from exc
                violations = contract.validate_event(event)
                if violations:
                    raise ValueError(f"event validation failed: {violations}")
                payload = json.dumps(
                    event, sort_keys=True, separators=(",", ":"), allow_nan=False
                )
                existing = con.execute(
                    "SELECT payload FROM event WHERE event_id=?", (event["event_id"],)
                ).fetchone()
                if existing is not None and existing[0] != payload:
                    raise ValueError("event_id_conflict")
                con.execute(
                    "INSERT OR IGNORE INTO event VALUES (?, ?)",
                    (event["event_id"], payload),
                )
                source_key = (
                    entry["sha256"],
                    source_metric["still_id"],
                    source_metric["metric_name"],
                )
                prior_source = con.execute(
                    "SELECT event_id FROM event_source WHERE snapshot=? AND still_id=? AND metric_name=?",
                    source_key,
                ).fetchone()
                if prior_source is not None and prior_source[0] != event["event_id"]:
                    raise ValueError("source_event_conflict")
                con.execute(
                    "INSERT OR IGNORE INTO event_source VALUES (?, ?, ?, ?)",
                    (*source_key, event["event_id"]),
                )
            counts = (entry["sha256"], len(events), len(stills), len(aggregates))
            previous = con.execute(
                "SELECT snapshot,event_count,still_count,aggregate_count FROM checkpoint WHERE snapshot=?",
                (entry["sha256"],),
            ).fetchone()
            if previous is not None and previous != counts:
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
    return {"events": len(events), "stills": len(stills), "aggregates": len(aggregates)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--supersedes-snapshot")
    args = parser.parse_args()
    contract = _load_module(args.contract, "collical_calibration_contract")
    print(json.dumps(build_index(args.manifest, args.index, contract), indent=2))


if __name__ == "__main__":
    main()
