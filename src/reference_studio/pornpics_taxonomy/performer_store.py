"""Persist performer-page observations. Read-only source evidence; no profile writes."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from .album import ensure_album_schema
from .performer import ParsedPerformerPage


def upsert_performer_observations(
    *,
    db_path: Path,
    parsed: ParsedPerformerPage,
    pornpics_slug: str,
    written_by: str = "reference_studio.pornpics_taxonomy.performer_store",
) -> int:
    db_path = Path(db_path)
    fetched = datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    conn = sqlite3.connect(str(db_path))
    try:
        ensure_album_schema(conn)
        with conn:
            conn.execute(
                "DELETE FROM performer_page_observation WHERE pornpics_slug = ?",
                (pornpics_slug,),
            )
            for row in parsed.observations:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO performer_page_observation(
                        pornpics_slug, label, value, values_json, profile_url,
                        fetched_at_utc, written_by, source_evidence,
                        confidence_tier, supersedes_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'verified_cpu', NULL)
                    """,
                    (
                        pornpics_slug,
                        row.label,
                        row.value,
                        json.dumps(row.values, ensure_ascii=False),
                        parsed.profile_url,
                        fetched,
                        written_by,
                        parsed.profile_url,
                    ),
                )
        return len(parsed.observations)
    finally:
        conn.close()
