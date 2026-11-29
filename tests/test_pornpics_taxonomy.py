from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from reference_studio.pornpics_taxonomy import (  # noqa: E402
    build_from_index,
    classify_tag,
    load_index,
    parse_tags,
)
from reference_studio.pornpics_taxonomy.parse import ParsedTag  # noqa: E402


def test_classify_amateur_blowjob():
    tag = ParsedTag(
        slug="amateur-blowjob",
        url="https://www.pornpics.com/tags/amateur-blowjob/",
        label="Amateur Blowjob",
        tokens=("amateur", "blowjob"),
    )
    row = classify_tag(tag)
    assert row.primary_category == "act_candidate"
    assert row.canonical_act_group == "oral"
    assert row.reliable is True


def test_classify_ai_tag_is_format_not_act():
    tag = ParsedTag(
        slug="ai-milf",
        url="https://www.pornpics.com/tags/ai-milf/",
        label="Ai Milf",
        tokens=("ai", "milf"),
    )
    row = classify_tag(tag)
    assert row.primary_category == "format"
    assert row.canonical_act_group is None


def test_build_db_from_fixture(tmp_path: Path):
    index = tmp_path / "tags_index_links.json"
    index.write_text(
        json.dumps(
            {
                "source_url": "https://www.pornpics.com/tags/",
                "fetched_at_utc": "2026-01-01T00:00:00Z",
                "links": [
                    "https://www.pornpics.com/tags/amateur-blowjob/",
                    "https://www.pornpics.com/tags/yoga-pants-ass/",
                ],
            }
        ),
        encoding="utf-8",
    )
    db = tmp_path / "pornpics_tags.db"
    result = build_from_index(index_json=index, db_path=db)
    assert result.tag_count == 2
    conn = sqlite3.connect(str(db))
    slugs = {
        row[0]
        for row in conn.execute("SELECT slug FROM pornpics_tag").fetchall()
    }
    conn.close()
    assert slugs == {"amateur-blowjob", "yoga-pants-ass"}


def test_sync_gold_performers(tmp_path: Path):
    manifest = ROOT / "data" / "pornpics" / "gold_performers.json"
    if not manifest.is_file():
        return
    db = tmp_path / "pornpics_tags.db"
    from reference_studio.pornpics_taxonomy.gold import sync_gold_roster

    result = sync_gold_roster(manifest_json=manifest, db_path=db)
    assert result.performer_count == 10
    conn = sqlite3.connect(str(db))
    rank1 = conn.execute(
        "SELECT display_name FROM gold_performer WHERE rank=1"
    ).fetchone()
    adria = conn.execute(
        "SELECT canonical_url, url_reliable FROM gold_performer WHERE slug='adria-fox'"
    ).fetchone()
    mapped = conn.execute(
        "SELECT COUNT(*) FROM gold_performer WHERE atlas_profile IS NOT NULL"
    ).fetchone()[0]
    conn.close()
    assert rank1[0] == "Adria Fox"
    assert adria[0] == "https://www.pornpics.com/?q=adria+fox"
    assert adria[1] == 1
    assert mapped == 9


def test_production_index_count_if_present():
    index = ROOT / "data" / "pornpics" / "tags_index_links.json"
    if not index.is_file():
        return
    snapshot = load_index(index)
    assert len(snapshot.links) >= 2900
    tags = parse_tags(snapshot)
    assert len(tags) == len(snapshot.links)