"""Shared Collical shadow test doubles (calibration contract + manifest factory)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import ClassVar


class Contract:
    REGISTRY: ClassVar[dict] = {
        "metrics": {
            "calibration.drop": {"unit": "ratio"},
            "calibration.upper_slope": {"unit": "degree"},
        }
    }

    def validate_event(self, event):
        return []


def make_manifest(root: Path, suffix: str) -> Path:
    folder = root / suffix
    folder.mkdir()
    source = folder / "calibration.db"
    with closing(sqlite3.connect(source)) as con, con:
        con.execute(
            "CREATE TABLE cui_execution_run (run_id TEXT, cohort_slug TEXT, executed_at TEXT)"
        )
        con.execute(
            "CREATE TABLE cui_generated_still (still_id TEXT, run_id TEXT, cell_key TEXT, camera TEXT, resolved_view TEXT, review_status TEXT)"
        )
        con.execute(
            "CREATE TABLE still_calibration_metric (still_id TEXT, metric_name TEXT, metric_value REAL, confidence TEXT, reliable INTEGER, extractor_source TEXT, abstain_reason TEXT)"
        )
        con.execute(
            "CREATE TABLE cell_correlation_matrix (corr_id TEXT, computed_at TEXT, checkpoint_name TEXT, cell_key TEXT, var_x TEXT, var_y TEXT, n_reliable_pairs INTEGER, pearson_r REAL, spearman_rho REAL, regression_slope REAL, p_value REAL, realism_alignment_verdict TEXT)"
        )
        con.execute(
            "INSERT INTO cui_execution_run VALUES (?, 'sample', '2026-11-29T00:00:00Z')",
            ("run-" + suffix,),
        )
        con.execute(
            "INSERT INTO cui_generated_still VALUES (?, ?, 'cell-1', 'side', 'one_breast', 'needs_review')",
            ("still-" + suffix, "run-" + suffix),
        )
        con.executemany(
            "INSERT INTO still_calibration_metric VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("still-" + suffix, "drop", 0.3, "high", 1, "cpu_geometry", ""),
                (
                    "still-" + suffix,
                    "upper_slope_deg",
                    None,
                    "abstained",
                    0,
                    "abstained",
                    "side view",
                ),
            ],
        )
        con.execute(
            "INSERT INTO cell_correlation_matrix VALUES (?, '2026-11-29T00:00:00Z', 'checkpoint', 'cell-1', 'drop', 'upper_slope_deg', 1, NULL, NULL, NULL, NULL, 'insufficient_n')",
            ("corr-" + suffix,),
        )
    manifest = folder / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "created_utc": "2026-11-29T19:17:02Z",
                "entries": [
                    {
                        "name": "calibration",
                        "status": "ok",
                        "snapshot": "calibration.db",
                        "source": str(source),
                        "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return manifest