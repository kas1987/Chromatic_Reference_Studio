"""External album tables in pornpics_tags.db (ADR-0004 / Issue #23)."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .atlas import DEFAULT_ATLAS_ROOT
from .gallery import ParsedGallery, pornstar_slug_to_atlas_slug
from .store import SCHEMA as TAG_SCHEMA

ALBUM_SCHEMA_VERSION = 3
_ATLAS_DIR_SLUG_RE = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)*$")

ALBUM_SCHEMA = """
CREATE TABLE IF NOT EXISTS external_album (
    gallery_id TEXT PRIMARY KEY,
    shoot_key TEXT NOT NULL UNIQUE,
    external_url TEXT NOT NULL,
    external_title TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL DEFAULT '',
    channels_json TEXT NOT NULL DEFAULT '[]',
    categories_json TEXT NOT NULL DEFAULT '[]',
    tags_json TEXT NOT NULL DEFAULT '[]',
    fetched_at_utc TEXT NOT NULL DEFAULT '',
    written_by TEXT NOT NULL DEFAULT '',
    source_evidence TEXT NOT NULL DEFAULT '',
    confidence_tier TEXT NOT NULL DEFAULT 'verified_cpu',
    supersedes_id TEXT
);

CREATE TABLE IF NOT EXISTS external_album_tag (
    gallery_id TEXT NOT NULL,
    tag_slug TEXT NOT NULL,
    tag_kind TEXT NOT NULL DEFAULT 'tag',
    linked INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (gallery_id, tag_slug, tag_kind),
    FOREIGN KEY (gallery_id) REFERENCES external_album(gallery_id)
);

CREATE INDEX IF NOT EXISTS idx_external_album_tag_slug
    ON external_album_tag(tag_slug);
CREATE INDEX IF NOT EXISTS idx_external_album_tag_linked
    ON external_album_tag(linked);

CREATE TABLE IF NOT EXISTS external_album_performer (
    gallery_id TEXT NOT NULL,
    pornpics_slug TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    profile_url TEXT NOT NULL DEFAULT '',
    atlas_profile TEXT,
    PRIMARY KEY (gallery_id, pornpics_slug),
    FOREIGN KEY (gallery_id) REFERENCES external_album(gallery_id)
);

CREATE INDEX IF NOT EXISTS idx_external_album_performer_atlas
    ON external_album_performer(atlas_profile);

CREATE TABLE IF NOT EXISTS external_category (
    slug TEXT PRIMARY KEY,
    label TEXT NOT NULL DEFAULT '',
    album_count INTEGER NOT NULL DEFAULT 0,
    facet_crosswalk_json TEXT NOT NULL DEFAULT '{}',
    written_by TEXT NOT NULL DEFAULT '',
    source_evidence TEXT NOT NULL DEFAULT '',
    confidence_tier TEXT NOT NULL DEFAULT 'verified_cpu',
    supersedes_id TEXT
);

CREATE TABLE IF NOT EXISTS performer_page_observation (
    pornpics_slug TEXT NOT NULL,
    label TEXT NOT NULL,
    value TEXT NOT NULL DEFAULT '',
    values_json TEXT NOT NULL DEFAULT '[]',
    profile_url TEXT NOT NULL DEFAULT '',
    fetched_at_utc TEXT NOT NULL DEFAULT '',
    written_by TEXT NOT NULL DEFAULT '',
    source_evidence TEXT NOT NULL DEFAULT '',
    confidence_tier TEXT NOT NULL DEFAULT 'verified_cpu',
    supersedes_id TEXT,
    PRIMARY KEY (pornpics_slug, label)
);
"""


@dataclass(frozen=True, slots=True)
class AlbumUpsertResult:
    gallery_id: str
    shoot_key: str
    linked_tag_count: int
    linked_performer_count: int
    tag_row_count: int
    performer_row_count: int


def ensure_album_schema(conn: sqlite3.Connection) -> None:
    """Create album tables and bump schema_meta when needed."""
    conn.executescript(TAG_SCHEMA)
    conn.executescript(ALBUM_SCHEMA)
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(external_album)").fetchall()}
    if "rating_pct" not in cols:
        conn.execute("ALTER TABLE external_album ADD COLUMN rating_pct INTEGER")
    if "views" not in cols:
        conn.execute("ALTER TABLE external_album ADD COLUMN views INTEGER")
    conn.execute(
        "INSERT OR REPLACE INTO schema_meta(key, value) VALUES (?, ?)",
        ("schema_version", str(ALBUM_SCHEMA_VERSION)),
    )
    conn.execute(
        "INSERT OR REPLACE INTO schema_meta(key, value) VALUES (?, ?)",
        ("album_schema_version", str(ALBUM_SCHEMA_VERSION)),
    )


def _known_tag_slugs(conn: sqlite3.Connection) -> set[str]:
    has = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pornpics_tag'"
    ).fetchone()
    if not has:
        return set()
    return {
        str(row[0])
        for row in conn.execute("SELECT slug FROM pornpics_tag").fetchall()
        if row[0]
    }


def _resolve_atlas_exact(
    pornpics_slug: str, *, atlas_root: Path
) -> str | None:
    atlas_slug = pornstar_slug_to_atlas_slug(pornpics_slug)
    if not atlas_slug or _ATLAS_DIR_SLUG_RE.fullmatch(atlas_slug) is None:
        return None
    root = Path(atlas_root)
    candidate = root / atlas_slug
    if not root.is_dir() or not candidate.is_dir():
        return None
    if candidate.resolve().parent != root.resolve():
        return None
    return atlas_slug


def upsert_external_album(
    *,
    db_path: Path,
    parsed: ParsedGallery,
    shoot_key: str,
    atlas_root: Path = DEFAULT_ATLAS_ROOT,
    written_by: str = "reference_studio.pornpics_taxonomy.album",
    source_evidence: str = "",
    confidence_tier: str = "verified_cpu",
    fetched_at_utc: str | None = None,
) -> AlbumUpsertResult:
    """Insert/replace one external album and its tag/performer rows."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    fetched = fetched_at_utc or (
        datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    )
    evidence = source_evidence or parsed.external_url

    conn = sqlite3.connect(str(db_path))
    try:
        ensure_album_schema(conn)
        known = _known_tag_slugs(conn)
        linked_tags = 0
        linked_performers = 0
        tag_rows = 0
        with conn:
            conn.execute(
                """
                INSERT INTO external_album(
                    gallery_id, shoot_key, external_url, external_title,
                    channel, channels_json, categories_json, tags_json,
                    fetched_at_utc, written_by, source_evidence,
                    confidence_tier, supersedes_id, rating_pct, views
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                ON CONFLICT(gallery_id) DO UPDATE SET
                    shoot_key=excluded.shoot_key,
                    external_url=excluded.external_url,
                    external_title=excluded.external_title,
                    channel=excluded.channel,
                    channels_json=excluded.channels_json,
                    categories_json=excluded.categories_json,
                    tags_json=excluded.tags_json,
                    fetched_at_utc=excluded.fetched_at_utc,
                    written_by=excluded.written_by,
                    source_evidence=excluded.source_evidence,
                    confidence_tier=excluded.confidence_tier,
                    rating_pct=excluded.rating_pct,
                    views=excluded.views
                """,
                (
                    parsed.gallery_id,
                    shoot_key,
                    parsed.external_url,
                    parsed.external_title,
                    parsed.channel,
                    json.dumps(parsed.channels, ensure_ascii=False),
                    json.dumps(parsed.categories, ensure_ascii=False),
                    json.dumps(parsed.tags, ensure_ascii=False),
                    fetched,
                    written_by,
                    evidence,
                    confidence_tier,
                    parsed.rating_pct,
                    parsed.views,
                ),
            )
            conn.execute(
                "DELETE FROM external_album_tag WHERE gallery_id = ?",
                (parsed.gallery_id,),
            )
            conn.execute(
                "DELETE FROM external_album_performer WHERE gallery_id = ?",
                (parsed.gallery_id,),
            )
            for kind, slugs in (
                ("category", parsed.categories),
                ("tag", parsed.tags),
            ):
                for slug in slugs:
                    linked = 1 if slug in known else 0
                    linked_tags += linked
                    tag_rows += 1
                    conn.execute(
                        """
                        INSERT INTO external_album_tag(
                            gallery_id, tag_slug, tag_kind, linked
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (parsed.gallery_id, slug, kind, linked),
                    )
            for performer in parsed.performers:
                atlas = _resolve_atlas_exact(
                    performer.pornpics_slug, atlas_root=Path(atlas_root)
                )
                if atlas:
                    linked_performers += 1
                conn.execute(
                    """
                    INSERT INTO external_album_performer(
                        gallery_id, pornpics_slug, display_name,
                        profile_url, atlas_profile
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        parsed.gallery_id,
                        performer.pornpics_slug,
                        performer.display_name,
                        performer.profile_url,
                        atlas,
                    ),
                )
            from .categories import refresh_category_buckets

            refresh_category_buckets(conn)
        return AlbumUpsertResult(
            gallery_id=parsed.gallery_id,
            shoot_key=shoot_key,
            linked_tag_count=linked_tags,
            linked_performer_count=linked_performers,
            tag_row_count=tag_rows,
            performer_row_count=len(parsed.performers),
        )
    finally:
        conn.close()
