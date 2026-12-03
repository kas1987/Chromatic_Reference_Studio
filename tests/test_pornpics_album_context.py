"""Issue #23: external album schema, gallery HTML parser, organize provenance, no act overwrite."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from reference_studio import organize, validator  # noqa: E402
from reference_studio.pornpics_taxonomy.album import (  # noqa: E402
    ensure_album_schema,
    upsert_external_album,
)
from reference_studio.pornpics_taxonomy.backfill import (  # noqa: E402
    ShootTarget,
    backfill_album_context,
    snapshot_plate_acts,
)
from reference_studio.pornpics_taxonomy.gallery import (  # noqa: E402
    ParsedGallery,
    extract_gallery_id,
    parse_gallery_html,
)
from reference_studio.pornpics_taxonomy.store import SCHEMA as TAG_SCHEMA  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pornpics"


def _write_img(path: Path, color: tuple[int, int, int] = (40, 60, 80)) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (64, 64), color)
    img.save(path, format="JPEG")
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed_tag_db(db: Path, slugs: list[str]) -> None:
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db))
    conn.executescript(TAG_SCHEMA)
    with conn:
        for slug in slugs:
            conn.execute(
                """
                INSERT OR REPLACE INTO pornpics_tag(
                    slug, url, label, tokens_json,
                    primary_category, canonical_act_group, visual_act_hint,
                    confidence, reliable, classify_source
                ) VALUES (?, ?, ?, ?, 'format', NULL, NULL, 'medium', 0, 'fixture')
                """,
                (
                    slug,
                    f"https://www.pornpics.com/tags/{slug}/",
                    slug.replace("-", " ").title(),
                    json.dumps(slug.split("-")),
                ),
            )
    conn.close()


def test_extract_gallery_id_accepts_slug_and_bare_numeric_urls() -> None:
    assert (
        extract_gallery_id(
            "https://www.pornpics.com/galleries/rachel-starr-gets-blowbanged-90778867/"
        )
        == "90778867"
    )
    assert (
        extract_gallery_id("https://www.pornpics.com/galleries/96890442/")
        == "96890442"
    )


def test_parse_gallery_html_extracts_title_channel_categories_tags_performers() -> None:
    html = (FIXTURES / "gallery_rachel_starr_90778867.html").read_text(encoding="utf-8")
    parsed = parse_gallery_html(
        html,
        gallery_url=(
            "https://www.pornpics.com/galleries/"
            "slutty-brunette-with-big-tits-rachel-starr-gets-blowbanged-and-bukkaked-90778867/"
        ),
    )
    assert isinstance(parsed, ParsedGallery)
    assert parsed.gallery_id == "90778867"
    assert parsed.external_title.startswith("Slutty brunette with big tits Rachel Starr")
    assert parsed.channel == "Brazzers"
    assert parsed.channels == ["Brazzers"]
    assert parsed.categories == ["blowjob", "big-tits", "brunette"]
    assert parsed.tags == ["bukkake", "blowbang", "cumshot"]
    assert [p.display_name for p in parsed.performers] == ["Rachel Starr", "Unknown Extra"]
    assert [p.pornpics_slug for p in parsed.performers] == ["rachel-starr", "unknown-extra"]


def test_parse_gallery_html_supports_multiple_channels() -> None:
    html = (FIXTURES / "gallery_multi_channel_59500405.html").read_text(encoding="utf-8")
    parsed = parse_gallery_html(
        html,
        gallery_url=(
            "https://www.pornpics.com/galleries/"
            "four-american-hotties-in-swimsuit-showing-off-their-sexy-booty-and-bare-legs-59500405/"
        ),
    )
    assert parsed.channels == ["Adult Time", "Fame Digital"]
    assert parsed.channel == "Adult Time"
    assert parsed.categories == ["outdoor", "blonde"]
    assert parsed.tags == ["nudist", "nature"]


def test_external_album_tables_and_exact_atlas_performer_link(tmp_path: Path) -> None:
    db = tmp_path / "pornpics_tags.db"
    _seed_tag_db(db, ["bukkake", "blowbang", "cumshot", "blowjob", "big-tits"])
    atlas = tmp_path / "atlas"
    (atlas / "rachel_starr").mkdir(parents=True)

    html = (FIXTURES / "gallery_rachel_starr_90778867.html").read_text(encoding="utf-8")
    parsed = parse_gallery_html(
        html,
        gallery_url=(
            "https://www.pornpics.com/galleries/"
            "slutty-brunette-with-big-tits-rachel-starr-gets-blowbanged-and-bukkaked-90778867/"
        ),
    )
    result = upsert_external_album(
        db_path=db,
        parsed=parsed,
        shoot_key="pornpics_90778867",
        atlas_root=atlas,
        written_by="test_pornpics_album_context",
    )
    assert result.gallery_id == "90778867"
    assert result.linked_tag_count == 5  # 3 tags + blowjob + big-tits (brunette missing)
    assert result.linked_performer_count == 1

    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    ensure_album_schema(conn)
    album = dict(
        conn.execute(
            "SELECT * FROM external_album WHERE gallery_id = ?", ("90778867",)
        ).fetchone()
    )
    assert album["external_title"].startswith("Slutty brunette")
    assert album["channel"] == "Brazzers"
    assert album["shoot_key"] == "pornpics_90778867"

    tag_rows = conn.execute(
        "SELECT tag_slug, tag_kind, linked FROM external_album_tag "
        "WHERE gallery_id = ? ORDER BY tag_kind, tag_slug",
        ("90778867",),
    ).fetchall()
    by_key = {(r["tag_slug"], r["tag_kind"]): r["linked"] for r in tag_rows}
    assert by_key[("blowjob", "category")] == 1
    assert by_key[("brunette", "category")] == 0  # not in pornpics_tag
    assert by_key[("bukkake", "tag")] == 1

    performers = {
        r["pornpics_slug"]: dict(r)
        for r in conn.execute(
            "SELECT * FROM external_album_performer WHERE gallery_id = ?",
            ("90778867",),
        )
    }
    assert performers["rachel-starr"]["atlas_profile"] == "rachel_starr"
    assert performers["unknown-extra"]["atlas_profile"] is None
    conn.close()


def test_organize_propagates_album_context_without_mutating_plate_acts(
    tmp_path: Path,
) -> None:
    root = tmp_path / "ref_lib"
    plate = root / "shoots" / "pornpics_90778867" / "plates" / "001.jpg"
    sha = _write_img(plate, (30, 50, 70))

    meta = {
        "source": "pornpics",
        "gallery_id": 90778867,
        "shoot_key": "pornpics_90778867",
        "url": (
            "https://www.pornpics.com/galleries/"
            "slutty-brunette-with-big-tits-rachel-starr-gets-blowbanged-and-bukkaked-90778867/"
        ),
        "title": "Rachel Starr gallery",
        "channel": "Brazzers",
        "external_tags": ["blowjob", "cumshot", "big_tits"],
        "categories": ["blowjob", "big-tits"],
        "canonical_act_group": "fluid_result",
    }
    (plate.parent.parent / "scrape_meta.json").write_text(
        json.dumps(meta), encoding="utf-8"
    )

    (root / "taxonomy_blueprint.json").write_text(
        json.dumps({"target_min": 3, "target_max": 5}), encoding="utf-8"
    )
    (root / "index.json").write_text(
        json.dumps({"schema_version": "1.0.0", "items": []}), encoding="utf-8"
    )

    shoots_db = tmp_path / "reference_shoots.db"
    with sqlite3.connect(str(shoots_db)) as sconn:
        sconn.executescript(
            """
            CREATE TABLE nsfw_album (
                album_id INTEGER PRIMARY KEY,
                shoot_key TEXT,
                url TEXT,
                title TEXT,
                status TEXT,
                photo_count INTEGER,
                plates_on_disk INTEGER,
                canonical_act_group TEXT,
                lanes_json TEXT,
                local_path TEXT,
                notes TEXT
            );
            CREATE TABLE nsfw_plate (
                plate_id INTEGER PRIMARY KEY,
                album_id INTEGER,
                shoot_key TEXT,
                canonical_slug TEXT,
                filename TEXT,
                path TEXT,
                pose_file TEXT,
                depth_file TEXT,
                outline_file TEXT,
                sha256 TEXT,
                width INTEGER,
                height INTEGER,
                atlas_profile TEXT,
                catalog_file TEXT,
                axes_json TEXT,
                tags_json TEXT
            );
            INSERT INTO nsfw_album VALUES (
                1, 'pornpics_90778867',
                'https://www.pornpics.com/galleries/rachel-starr-90778867/',
                'Rachel Starr shoot', 'ingested', 1, 1, 'body_only',
                '["oral"]', 'shoots/pornpics_90778867', ''
            );
            """
        )
        sconn.execute(
            "INSERT INTO nsfw_plate VALUES "
            "(?, ?, ?, ?, ?, ?, '', '', '', ?, 640, 640, '', '', ?, '[]')",
            (
                101,
                1,
                "pornpics_90778867",
                "oral__pp__001",
                "001.jpg",
                "shoots/pornpics_90778867/plates/001.jpg",
                sha,
                '{"act_group": "oral", "visual_act": "blowjob"}',
            ),
        )

    # Locked Training Act must survive provenance backfill
    db_path = root / "reference_library.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE plate_depth_tags (
                plate_id TEXT PRIMARY KEY,
                source_table TEXT NOT NULL,
                sha256 TEXT NOT NULL DEFAULT '',
                plate_file TEXT NOT NULL,
                act_group TEXT,
                review_status TEXT NOT NULL DEFAULT 'draft',
                written_by TEXT NOT NULL DEFAULT 'human_tagger',
                source_evidence TEXT NOT NULL DEFAULT '',
                confidence_tier TEXT NOT NULL DEFAULT 'verified_cpu',
                supersedes_id TEXT,
                updated_at TEXT NOT NULL DEFAULT ''
            );
            """
        )
        conn.execute(
            """
            INSERT INTO plate_depth_tags (
                plate_id, source_table, sha256, plate_file, act_group,
                review_status, confidence_tier, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "101",
                "shoot_plates",
                sha,
                "shoots/pornpics_90778867/plates/001.jpg",
                "hands_and_feet",
                "locked",
                "locked_human",
                "2026-12-03T00:00:00Z",
            ),
        )

    before_machine = "oral"
    before_training = "hands_and_feet"

    organize.organize_reference_library(root, apply=True, shoots_db_path=shoots_db)

    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        shoot = dict(
            conn.execute(
                "SELECT * FROM shoots WHERE shoot_key = 'pornpics_90778867'"
            ).fetchone()
        )
        assert shoot["source"] == "pornpics"
        assert shoot["channel"] == "Brazzers"
        assert "blowjob" in json.loads(shoot["external_tags_json"])
        assert "cumshot" in json.loads(shoot["external_tags_json"])

        plate_act = conn.execute(
            "SELECT act_group FROM shoot_plates WHERE shoot_key = 'pornpics_90778867'"
        ).fetchone()[0]
        assert plate_act == before_machine

        training = conn.execute(
            "SELECT act_group, review_status FROM plate_depth_tags "
            "WHERE plate_file LIKE '%pornpics_90778867%'"
        ).fetchone()
        assert training[0] == before_training
        assert training[1] == "locked"

    # Simulate Issue #23 album backfill refreshing scrape_meta, then organize again
    meta["channel"] = "Brazzers Exxtra"
    meta["external_tags"] = ["blowjob", "cumshot", "big_tits", "bukkake"]
    (plate.parent.parent / "scrape_meta.json").write_text(
        json.dumps(meta), encoding="utf-8"
    )
    organize.organize_reference_library(root, apply=True, shoots_db_path=shoots_db)

    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        shoot2 = dict(
            conn.execute(
                "SELECT * FROM shoots WHERE shoot_key = 'pornpics_90778867'"
            ).fetchone()
        )
        assert shoot2["channel"] == "Brazzers Exxtra"
        tags2 = json.loads(shoot2["external_tags_json"])
        for expected in ("blowjob", "cumshot", "big_tits", "bukkake"):
            assert expected in tags2
        assert (
            conn.execute(
                "SELECT act_group FROM shoot_plates WHERE shoot_key = 'pornpics_90778867'"
            ).fetchone()[0]
            == before_machine
        )
        assert (
            conn.execute(
                "SELECT act_group FROM plate_depth_tags "
                "WHERE plate_file LIKE '%pornpics_90778867%'"
            ).fetchone()[0]
            == before_training
        )

    rep = validator.validate_reference_library(root, check_images=False)
    assert rep["db_stats"]["missing_shoots_provenance_columns"] == []


def test_backfill_from_fixture_html_updates_db_without_act_mutation(tmp_path: Path) -> None:
    pornpics_db = tmp_path / "pornpics_tags.db"
    _seed_tag_db(pornpics_db, ["bukkake", "blowbang", "cumshot", "blowjob", "big-tits"])
    atlas = tmp_path / "atlas"
    (atlas / "rachel_starr").mkdir(parents=True)

    ref = tmp_path / "ref"
    shoot_dir = ref / "shoots" / "pornpics_90778867"
    plate = shoot_dir / "plates" / "001.jpg"
    sha = _write_img(plate)
    meta_path = shoot_dir / "scrape_meta.json"
    meta_path.write_text(
        json.dumps(
            {
                "source": "pornpics",
                "gallery_id": 90778867,
                "shoot_key": "pornpics_90778867",
                "url": (
                    "https://www.pornpics.com/galleries/"
                    "slutty-brunette-with-big-tits-rachel-starr-"
                    "gets-blowbanged-and-bukkaked-90778867/"
                ),
                "title": "old title",
            }
        ),
        encoding="utf-8",
    )

    library_db = ref / "reference_library.db"
    with sqlite3.connect(str(library_db)) as conn:
        conn.executescript(
            """
            CREATE TABLE shoots (
                album_id INTEGER PRIMARY KEY,
                shoot_key TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'unknown',
                photo_count INTEGER NOT NULL DEFAULT 0,
                plates_on_disk INTEGER NOT NULL DEFAULT 0,
                canonical_act_group TEXT NOT NULL DEFAULT '',
                lanes_json TEXT NOT NULL DEFAULT '[]',
                local_path TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE shoot_plates (
                plate_id INTEGER PRIMARY KEY,
                shoot_key TEXT NOT NULL,
                act_group TEXT NOT NULL,
                plate_file TEXT NOT NULL,
                sha256 TEXT NOT NULL
            );
            CREATE TABLE plate_depth_tags (
                plate_id TEXT PRIMARY KEY,
                act_group TEXT NOT NULL,
                review_status TEXT NOT NULL
            );
            """
        )
        conn.execute(
            "INSERT INTO shoots (album_id, shoot_key, local_path) VALUES (1, ?, ?)",
            ("pornpics_90778867", "shoots/pornpics_90778867"),
        )
        conn.execute(
            "INSERT INTO shoot_plates VALUES (?, ?, ?, ?, ?)",
            (
                101,
                "pornpics_90778867",
                "oral",
                "shoots/pornpics_90778867/plates/001.jpg",
                sha,
            ),
        )
        conn.execute(
            "INSERT INTO plate_depth_tags VALUES (?, ?, ?)",
            ("101", "hands_and_feet", "locked"),
        )

    html = (FIXTURES / "gallery_rachel_starr_90778867.html").read_text(encoding="utf-8")
    before = snapshot_plate_acts(library_db)
    state_path = tmp_path / "state.json"
    target = ShootTarget(
        shoot_key="pornpics_90778867",
        gallery_id="90778867",
        external_url=(
            "https://www.pornpics.com/galleries/"
            "slutty-brunette-with-big-tits-rachel-starr-gets-blowbanged-and-bukkaked-90778867/"
        ),
        local_path="shoots/pornpics_90778867",
        scrape_meta_path=meta_path,
    )
    summary = backfill_album_context(
        targets=[target],
        fetch_html=lambda _url: html,
        pornpics_db=pornpics_db,
        library_db=library_db,
        atlas_root=atlas,
        state_path=state_path,
        sleep_fn=lambda _s: None,
        delay_range=(0.0, 0.0),
    )
    assert summary.done == 1
    assert summary.failed == 0
    assert snapshot_plate_acts(library_db) == before

    with sqlite3.connect(str(library_db)) as conn:
        conn.row_factory = sqlite3.Row
        shoot = dict(conn.execute("SELECT * FROM shoots").fetchone())
    assert shoot["channel"] == "Brazzers"
    assert "blowjob" in json.loads(shoot["external_tags_json"])
    assert "cumshot" in json.loads(shoot["external_tags_json"])

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["channel"] == "Brazzers"
    assert meta["title"].startswith("Slutty brunette")

    with sqlite3.connect(str(pornpics_db)) as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM external_album WHERE gallery_id='90778867'"
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT atlas_profile FROM external_album_performer "
                "WHERE pornpics_slug='rachel-starr'"
            ).fetchone()[0]
            == "rachel_starr"
        )
