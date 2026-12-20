"""First-class PornPics Category buckets and a read-only plate-facet crosswalk."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .album import ensure_album_schema

# Neutral / action vocabulary borrowed from plate_facets.json. Categories never
# auto-lock Training Act; this map is display/query context only.
_FACET_HINTS: dict[str, dict[str, str]] = {
    "blowjob": {"facet": "actions", "value": "blowjob"},
    "handjob": {"facet": "actions", "value": "handjob"},
    "footjob": {"facet": "actions", "value": "footjob"},
    "cunnilingus": {"facet": "actions", "value": "cunnilingus"},
    "anal": {"facet": "actions", "value": "anal"},
    "lesbian": {"facet": "cast", "value": "partner"},
    "solo": {"facet": "cast", "value": "solo"},
    "threesome": {"facet": "cast", "value": "multi"},
    "gangbang": {"facet": "cast", "value": "multi"},
    "outdoor": {"facet": "scene_style.setting", "value": "outdoor"},
    "bedroom": {"facet": "scene_style.setting", "value": "bedroom"},
    "bathroom": {"facet": "scene_style.setting", "value": "bathroom"},
    "office": {"facet": "scene_style.setting", "value": "office"},
    "lingerie": {"facet": "scene_style.styling", "value": "lingerie"},
    "bikini": {"facet": "scene_style.styling", "value": "bikini"},
    "stockings": {"facet": "scene_style.styling", "value": "stockings"},
    "nude": {"facet": "scene_style.styling", "value": "nude"},
}


def refresh_category_buckets(conn: sqlite3.Connection) -> int:
    """Rebuild queryable Category buckets from external_album_tag. Returns row count."""
    ensure_album_schema(conn)
    conn.execute("DELETE FROM external_category")
    rows = conn.execute(
        """
        SELECT tag_slug, COUNT(*) AS album_count
        FROM external_album_tag
        WHERE tag_kind = 'category'
        GROUP BY tag_slug
        ORDER BY tag_slug
        """
    ).fetchall()
    for slug, album_count in rows:
        hint = _FACET_HINTS.get(str(slug).replace("_", "-").lower())
        conn.execute(
            """
            INSERT INTO external_category(
                slug, label, album_count, facet_crosswalk_json,
                written_by, source_evidence, confidence_tier, supersedes_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL)
            """,
            (
                str(slug),
                str(slug).replace("-", " ").title(),
                int(album_count),
                json.dumps(hint or {}, ensure_ascii=False),
                "reference_studio.pornpics_taxonomy.categories",
                "external_album_tag.tag_kind=category",
                "verified_cpu",
            ),
        )
    return len(rows)


def list_category_buckets(db_path: Path) -> list[dict[str, Any]]:
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        has = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='external_category'"
        ).fetchone()
        if not has:
            return []
        return [dict(row) for row in conn.execute(
            "SELECT * FROM external_category ORDER BY slug"
        )]
    finally:
        conn.close()


def crosswalk_category_to_facet(slug: str) -> dict[str, str] | None:
    """Read-only hint. Never writes Training Act or plate_depth_tags."""
    key = str(slug or "").strip().lower().replace("_", "-")
    hint = _FACET_HINTS.get(key)
    return dict(hint) if hint else None
