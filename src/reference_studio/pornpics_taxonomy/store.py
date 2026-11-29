from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from .classify import TagClassification, classify_tag
from .parse import ParsedTag, load_index, parse_tags

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ingest_snapshot (
    snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_path TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    source_url TEXT NOT NULL,
    fetched_at_utc TEXT NOT NULL DEFAULT '',
    written_by TEXT NOT NULL DEFAULT '',
    link_count INTEGER NOT NULL,
    built_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pornpics_tag (
    slug TEXT PRIMARY KEY,
    url TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL,
    tokens_json TEXT NOT NULL,
    primary_category TEXT NOT NULL,
    canonical_act_group TEXT,
    visual_act_hint TEXT,
    confidence TEXT NOT NULL,
    reliable INTEGER NOT NULL,
    classify_source TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tag_act ON pornpics_tag(canonical_act_group);
CREATE INDEX IF NOT EXISTS idx_tag_category ON pornpics_tag(primary_category);
CREATE INDEX IF NOT EXISTS idx_tag_confidence ON pornpics_tag(confidence);
"""


@dataclass(frozen=True, slots=True)
class TaxonomyBuildResult:
    db_path: Path
    tag_count: int
    act_candidate_count: int
    source_sha256: str
    snapshot_id: int


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT OR REPLACE INTO schema_meta(key, value) VALUES (?, ?)",
        ("schema_version", str(SCHEMA_VERSION)),
    )
    return conn


def export_summary_json(db_path: Path, out_json: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT canonical_act_group AS act_group, COUNT(*) AS count
        FROM pornpics_tag
        WHERE canonical_act_group IS NOT NULL
        GROUP BY canonical_act_group
        ORDER BY count DESC
        """
    ).fetchall()
    cats = conn.execute(
        """
        SELECT primary_category, COUNT(*) AS count
        FROM pornpics_tag
        GROUP BY primary_category
        ORDER BY count DESC
        """
    ).fetchall()
    meta = {
        row["key"]: row["value"]
        for row in conn.execute("SELECT key, value FROM schema_meta").fetchall()
    }
    snapshot = conn.execute(
        "SELECT * FROM ingest_snapshot ORDER BY snapshot_id DESC LIMIT 1"
    ).fetchone()
    conn.close()
    payload = {
        "written_by": "reference_studio.pornpics_taxonomy",
        "source_evidence": snapshot["source_sha256"] if snapshot else None,
        "confidence_tier": "verified_cpu",
        "supersedes_id": None,
        "db_path": str(db_path),
        "schema_version": meta.get("schema_version"),
        "tag_count": sum(row["count"] for row in cats),
        "by_primary_category": {row["primary_category"]: row["count"] for row in cats},
        "by_canonical_act_group": {row["act_group"]: row["count"] for row in rows},
        "latest_snapshot": dict(snapshot) if snapshot else None,
    }
    out_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def build_from_index(
    *,
    index_json: Path,
    db_path: Path,
    replace_tags: bool = True,
) -> TaxonomyBuildResult:
    """Parse the harvested tag index and materialize SQLite taxonomy (no tag-page crawl)."""
    snapshot = load_index(index_json)
    tags = parse_tags(snapshot)
    source_sha256 = _sha256_file(index_json)
    built_at = datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    conn = _connect(db_path)
    try:
        with conn:
            cursor = conn.execute(
                """
                INSERT INTO ingest_snapshot(
                    source_path, source_sha256, source_url, fetched_at_utc,
                    written_by, link_count, built_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot.source_path,
                    source_sha256,
                    snapshot.source_url,
                    snapshot.fetched_at_utc,
                    snapshot.written_by,
                    len(tags),
                    built_at,
                ),
            )
            snapshot_id = int(cursor.lastrowid)

            if replace_tags:
                conn.execute("DELETE FROM pornpics_tag")

            act_candidates = 0
            for tag in tags:
                classification = classify_tag(tag)
                _insert_tag(conn, tag, classification)
                if classification.primary_category == "act_candidate":
                    act_candidates += 1

        conn.commit()
    finally:
        conn.close()

    return TaxonomyBuildResult(
        db_path=db_path,
        tag_count=len(tags),
        act_candidate_count=act_candidates,
        source_sha256=source_sha256,
        snapshot_id=snapshot_id,
    )


def _insert_tag(conn: sqlite3.Connection, tag: ParsedTag, row: TagClassification) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO pornpics_tag(
            slug, url, label, tokens_json,
            primary_category, canonical_act_group, visual_act_hint,
            confidence, reliable, classify_source
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            tag.slug,
            tag.url,
            tag.label,
            json.dumps(tag.tokens, separators=(",", ":")),
            row.primary_category,
            row.canonical_act_group,
            row.visual_act_hint,
            row.confidence,
            1 if row.reliable else 0,
            row.source,
        ),
    )


def tag_row_to_dict(tag: ParsedTag, classification: TagClassification) -> dict:
    return {
        "slug": tag.slug,
        "url": tag.url,
        "label": tag.label,
        "tokens": list(tag.tokens),
        **asdict(classification),
    }