from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

EXPLORE_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS explore_item (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    kind TEXT NOT NULL,
    primary_tag_url TEXT NOT NULL,
    related_tag_urls_json TEXT NOT NULL DEFAULT '[]',
    search_url TEXT NOT NULL,
    atlas_profile TEXT,
    status TEXT NOT NULL DEFAULT 'queued',
    classify_source TEXT NOT NULL DEFAULT 'explore_queue_v1'
);

CREATE INDEX IF NOT EXISTS idx_explore_status ON explore_item(status);
"""


@dataclass(frozen=True, slots=True)
class ExploreSyncResult:
    db_path: Path
    item_count: int
    manifest_sha256: str


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sync_explore_queue(
    *, manifest_json: Path, db_path: Path, replace: bool = True
) -> ExploreSyncResult:
    manifest = json.loads(manifest_json.read_text(encoding="utf-8"))
    items = manifest.get("items")
    if not isinstance(items, list):
        raise ValueError("explore manifest must contain items array")
    manifest_sha = _sha256_file(manifest_json)

    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.executescript(EXPLORE_SCHEMA)
    conn.execute(
        "INSERT OR REPLACE INTO schema_meta(key, value) VALUES (?, ?)",
        ("explore_manifest_sha256", manifest_sha),
    )
    with conn:
        if replace:
            conn.execute("DELETE FROM explore_item")
        for row in items:
            conn.execute(
                """
                INSERT OR REPLACE INTO explore_item(
                    id, title, kind, primary_tag_url, related_tag_urls_json,
                    search_url, atlas_profile, status, classify_source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(row["id"]),
                    str(row["title"]),
                    str(row.get("kind") or "unknown"),
                    str(row["primary_tag_url"]),
                    json.dumps(row.get("related_tag_urls") or [], separators=(",", ":")),
                    str(row["search_url"]),
                    row.get("atlas_profile"),
                    str(row.get("status") or "queued"),
                    "explore_queue_v1",
                ),
            )
    conn.close()
    return ExploreSyncResult(db_path=db_path, item_count=len(items), manifest_sha256=manifest_sha)