from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote_plus

from .atlas import DEFAULT_ATLAS_ROOT, enrich_performers_with_atlas

DEFAULT_BASE = "https://www.pornpics.com"

GOLD_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS gold_performer (
    slug TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    rank INTEGER NOT NULL,
    tier TEXT NOT NULL DEFAULT 'gold',
    canonical_url TEXT NOT NULL,
    pornstar_path TEXT NOT NULL DEFAULT '',
    url_reliable INTEGER NOT NULL DEFAULT 1,
    search_fallback_url TEXT,
    atlas_profile TEXT,
    atlas_confidence TEXT,
    atlas_reliable INTEGER,
    notes TEXT,
    classify_source TEXT NOT NULL DEFAULT 'gold_manifest_v1'
);

CREATE INDEX IF NOT EXISTS idx_gold_rank ON gold_performer(rank);
CREATE INDEX IF NOT EXISTS idx_gold_tier ON gold_performer(tier);
"""


@dataclass(frozen=True, slots=True)
class GoldSyncResult:
    db_path: Path
    performer_count: int
    manifest_sha256: str
    tier: str


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ensure_gold_columns(conn: sqlite3.Connection) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(gold_performer)").fetchall()}
    for col_name, col_def in (
        ("atlas_confidence", "TEXT"),
        ("atlas_reliable", "INTEGER"),
    ):
        if col_name not in existing:
            conn.execute(f"ALTER TABLE gold_performer ADD COLUMN {col_name} {col_def}")


def load_gold_manifest(manifest_json: Path) -> dict:
    return json.loads(manifest_json.read_text(encoding="utf-8"))


def _performer_url(base: str, path: str) -> str:
    return f"{base.rstrip('/')}/{path.lstrip('/')}"


def _search_url(base: str, display_name: str) -> str:
    return f"{base.rstrip('/')}/?q={quote_plus(display_name)}"


def sync_gold_roster(
    *,
    manifest_json: Path,
    db_path: Path,
    replace: bool = True,
    atlas_root: Path = DEFAULT_ATLAS_ROOT,
) -> GoldSyncResult:
    """Materialize the human gold/favorited performer list into SQLite."""
    manifest = load_gold_manifest(manifest_json)
    performers = manifest.get("performers")
    if not isinstance(performers, list) or not performers:
        raise ValueError("gold manifest must contain a non-empty performers array")
    root = Path(str(manifest.get("atlas_root") or atlas_root))
    performers = enrich_performers_with_atlas(performers, atlas_root=root)

    base = str(manifest.get("base_url") or DEFAULT_BASE)
    tier = str(manifest.get("tier") or "gold")
    manifest_sha = _sha256_file(manifest_json)
    built_at = datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.executescript(GOLD_SCHEMA)
    _ensure_gold_columns(conn)
    conn.execute(
        "INSERT OR REPLACE INTO schema_meta(key, value) VALUES (?, ?)",
        ("gold_manifest_sha256", manifest_sha),
    )
    conn.execute(
        "INSERT OR REPLACE INTO schema_meta(key, value) VALUES (?, ?)",
        ("gold_built_at_utc", built_at),
    )

    with conn:
        if replace:
            conn.execute("DELETE FROM gold_performer WHERE tier = ?", (tier,))
        for row in performers:
            slug = str(row["slug"]).strip().lower()
            display_name = str(row["display_name"]).strip()
            rank = int(row["rank"])
            explicit = row.get("canonical_url")
            if isinstance(explicit, str) and explicit.strip():
                canonical = explicit.strip()
                path = str(row.get("pornstar_path") or "").strip()
                url_reliable = 1
                search_fallback = canonical if row.get("link_kind") == "search" else None
                note = str(row.get("url_note") or "").strip() or None
            else:
                path = str(row.get("pornstar_path") or f"pornstars/{slug}/")
                canonical = _performer_url(base, path)
                note = str(row.get("url_note") or "").strip() or None
                url_reliable = 0 if note else 1
                search_fallback = _search_url(base, display_name) if not url_reliable else None
            conn.execute(
                """
                INSERT OR REPLACE INTO gold_performer(
                    slug, display_name, rank, tier, canonical_url, pornstar_path,
                    url_reliable, search_fallback_url, atlas_profile, atlas_confidence,
                    atlas_reliable, notes, classify_source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    slug,
                    display_name,
                    rank,
                    tier,
                    canonical,
                    path,
                    url_reliable,
                    search_fallback,
                    row.get("atlas_profile"),
                    row.get("atlas_confidence"),
                    1 if row.get("atlas_reliable") else 0,
                    note or None,
                    "gold_manifest_v1",
                ),
            )
    conn.close()

    return GoldSyncResult(
        db_path=db_path,
        performer_count=len(performers),
        manifest_sha256=manifest_sha,
        tier=tier,
    )


def write_atlas_back_to_manifest(manifest_json: Path, performers: list[dict]) -> None:
    manifest = load_gold_manifest(manifest_json)
    manifest["performers"] = performers
    manifest_json.write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def export_gold_json(db_path: Path, out_json: Path, *, tier: str | None = None) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    if tier:
        rows = conn.execute(
            "SELECT * FROM gold_performer WHERE tier = ? ORDER BY rank ASC",
            (tier,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM gold_performer ORDER BY rank ASC"
        ).fetchall()
    meta = {
        row["key"]: row["value"]
        for row in conn.execute(
            "SELECT key, value FROM schema_meta WHERE key LIKE 'gold_%'"
        ).fetchall()
    }
    conn.close()
    payload = {
        "written_by": "reference_studio.pornpics_taxonomy.gold",
        "source_evidence": meta.get("gold_manifest_sha256"),
        "confidence_tier": "locked_human",
        "supersedes_id": None,
        "tier": tier or (rows[0]["tier"] if rows else "gold"),
        "count": len(rows),
        "performers": [dict(row) for row in rows],
        "meta": meta,
    }
    out_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")