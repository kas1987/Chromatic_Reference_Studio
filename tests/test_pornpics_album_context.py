"""Issue #23: external album schema, gallery HTML parser, organize provenance, no act overwrite."""

from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest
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
    ParsedPerformer,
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
    assert meta["categories"] == ["blowjob", "big_tits", "brunette"]
    assert "big-tits" not in meta["categories"] + meta["tags"] + meta["external_tags"]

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


def _load_script(module_name: str, filename: str):
    path = ROOT / "scripts" / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _shoots_db(path: Path, rows: list[tuple[str, str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(path)) as conn:
        conn.execute(
            """
            CREATE TABLE shoots (
                shoot_key TEXT NOT NULL,
                local_path TEXT NOT NULL DEFAULT '',
                external_url TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.executemany("INSERT INTO shoots VALUES (?, ?, ?)", rows)


_GALLERY_URL = (
    "https://www.pornpics.com/galleries/"
    "top-1000000-babes-90778867/"
)


def test_extract_gallery_id_uses_trailing_segment_not_embedded_digits() -> None:
    assert extract_gallery_id(_GALLERY_URL) == "90778867"
    assert (
        extract_gallery_id("https://www.pornpics.com/galleries/96890442/?page=2")
        == "96890442"
    )


def test_parse_gallery_html_rejects_pages_without_gallery_markup() -> None:
    with pytest.raises(ValueError, match="gallery markup"):
        parse_gallery_html(
            "<html><title>Removed</title><h1>This gallery was removed</h1></html>",
            gallery_url="https://www.pornpics.com/galleries/90778867/",
        )


def test_parse_gallery_html_keeps_profile_slugs_only_and_dedupes() -> None:
    html = """
    <div class="gallery-info">
      <h1>Rachel Starr</h1>
      <div class="gallery-info__item">Models:
        <a href="/pornstars/rachel-starr/">Rachel Starr</a>
        <a href="/pornstars/rachel-starr/">Rachel Starr</a>
        <a href="/models/not-real/">Not Real</a>
      </div>
      <div class="gallery-info__item">Views: 10</div>
    </div>
    """
    parsed = parse_gallery_html(
        html,
        gallery_url="https://www.pornpics.com/galleries/rachel-starr-90778867/",
    )
    assert [p.pornpics_slug for p in parsed.performers] == ["rachel-starr"]
    assert parsed.performers[0].profile_url == (
        "https://www.pornpics.com/pornstars/rachel-starr/"
    )


def test_atlas_link_rejects_parent_traversal_slug(tmp_path: Path) -> None:
    atlas = tmp_path / "atlas"
    atlas.mkdir()
    parsed = ParsedGallery(
        gallery_id="90778867",
        external_url="https://www.pornpics.com/galleries/90778867/",
        external_title="Rachel",
        channel="",
        performers=[
            ParsedPerformer("Dot Dot", "..", "https://www.pornpics.com/pornstars/../"),
            ParsedPerformer("Nested", "foo/bar", "https://www.pornpics.com/pornstars/foo/"),
        ],
    )
    upsert_external_album(
        db_path=tmp_path / "pornpics_tags.db",
        parsed=parsed,
        shoot_key="pornpics_90778867",
        atlas_root=atlas,
    )
    with sqlite3.connect(str(tmp_path / "pornpics_tags.db")) as conn:
        rows = dict(
            conn.execute(
                "SELECT pornpics_slug, atlas_profile FROM external_album_performer"
            )
        )
    assert rows[".."] is None
    assert rows["foo/bar"] is None


def test_provenance_normalizes_hyphen_and_underscore_tags() -> None:
    prov = organize._derive_shoot_provenance(
        shoot_key="pornpics_90778867",
        scrape_meta={
            "source": "pornpics",
            "external_tags": ["big_tits"],
            "categories": ["big-tits", "blowjob"],
            "tags": ["Big_Tits", "cum-shot"],
        },
    )
    assert json.loads(prov["external_tags_json"]) == ["big_tits", "blowjob", "cum_shot"]


def test_album_meta_writers_store_normalized_tags() -> None:
    html = (FIXTURES / "gallery_rachel_starr_90778867.html").read_text(encoding="utf-8")
    url = (
        "https://www.pornpics.com/galleries/"
        "slutty-brunette-with-big-tits-rachel-starr-gets-blowbanged-and-bukkaked-90778867/"
    )
    scrape = _load_script("scrape_pornpics_shoots_tags", "scrape_pornpics_shoots.py")
    meta = scrape.album_fields_from_html(html, url)["meta"]
    assert meta["categories"] == ["blowjob", "big_tits", "brunette"]
    assert meta["tags"] == ["bukkake", "blowbang", "cumshot"]
    assert meta["external_tags"] == [
        "blowjob",
        "big_tits",
        "brunette",
        "bukkake",
        "blowbang",
        "cumshot",
    ]
    assert "big-tits" not in meta["categories"] + meta["tags"] + meta["external_tags"]


def test_discover_skips_metadata_outside_the_library(tmp_path: Path) -> None:
    from reference_studio.pornpics_taxonomy.backfill import discover_pornpics_targets

    ref = tmp_path / "ref"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "scrape_meta.json").write_text(
        json.dumps({"url": "https://evil.example/pwn", "gallery_id": "111111"}),
        encoding="utf-8",
    )
    valid_meta = ref / "shoots" / "pornpics_333333" / "scrape_meta.json"
    valid_meta.parent.mkdir(parents=True)
    valid_meta.write_text(
        json.dumps(
            {
                "url": "https://www.pornpics.com/galleries/333333/",
                "gallery_id": "333333",
            }
        ),
        encoding="utf-8",
    )
    library_db = ref / "reference_library.db"
    _shoots_db(
        library_db,
        [
            ("pornpics_111111", str(outside), ""),
            ("pornpics_222222", "../outside", ""),
            ("pornpics_333333", "shoots/pornpics_333333", ""),
        ],
    )
    targets = discover_pornpics_targets(ref_lib=ref, library_db=library_db)
    by_key = {t.shoot_key: t for t in targets}
    assert "evil.example" not in by_key["pornpics_111111"].external_url
    assert by_key["pornpics_111111"].scrape_meta_path is None
    assert "evil.example" not in by_key["pornpics_222222"].external_url
    assert by_key["pornpics_333333"].external_url.endswith("/galleries/333333/")
    assert by_key["pornpics_333333"].scrape_meta_path == valid_meta.resolve()

    linked = ref / "shoots" / "linked"
    linked.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(outside, linked, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlink unavailable: {exc}")
    escaped = linked / "pornpics_444444"
    escaped.mkdir()
    (escaped / "scrape_meta.json").write_text(
        json.dumps({"url": "https://evil.example/linked", "gallery_id": "444444"}),
        encoding="utf-8",
    )
    again = discover_pornpics_targets(ref_lib=ref, library_db=library_db)
    assert all("evil.example" not in t.external_url for t in again)
    assert all(t.shoot_key != "pornpics_444444" for t in again)


def test_backfill_stops_on_captcha_without_writing(tmp_path: Path) -> None:
    pornpics_db = tmp_path / "pornpics_tags.db"
    html = (FIXTURES / "gallery_rachel_starr_90778867.html").read_text(encoding="utf-8")
    url = (
        "https://www.pornpics.com/galleries/"
        "slutty-brunette-with-big-tits-rachel-starr-gets-blowbanged-and-bukkaked-90778867/"
    )
    parsed = parse_gallery_html(html, gallery_url=url)
    upsert_external_album(
        db_path=pornpics_db,
        parsed=parsed,
        shoot_key="pornpics_90778867",
        atlas_root=tmp_path / "atlas",
    )
    state_path = tmp_path / "state.json"
    fetches = {"n": 0}

    def fetch(_url: str) -> str:
        fetches["n"] += 1
        return (
            "<html><body><div class='g-recaptcha'></div>"
            "<div class='hcaptcha'></div></body></html>"
        )

    summary = backfill_album_context(
        targets=[
            ShootTarget("pornpics_90778867", "90778867", url),
            ShootTarget(
                "pornpics_111111",
                "111111",
                "https://www.pornpics.com/galleries/111111/",
            ),
        ],
        fetch_html=fetch,
        pornpics_db=pornpics_db,
        library_db=None,
        atlas_root=tmp_path / "atlas",
        state_path=state_path,
        sleep_fn=lambda _s: None,
        delay_range=(0.0, 0.0),
        update_library=False,
    )
    assert summary.blocked is True
    assert summary.done == 0
    assert fetches["n"] == 1
    with sqlite3.connect(str(pornpics_db)) as conn:
        title = conn.execute(
            "SELECT external_title FROM external_album WHERE gallery_id='90778867'"
        ).fetchone()[0]
    assert title.startswith("Slutty brunette")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert "pornpics_90778867" not in state["completed"]


def test_backfill_does_not_treat_url_digits_as_http_block(tmp_path: Path) -> None:
    html = (FIXTURES / "gallery_multi_channel_59500405.html").read_text(encoding="utf-8")
    calls: list[str] = []

    def fetch(url: str) -> str:
        calls.append(url)
        if len(calls) == 1:
            raise RuntimeError(
                "404 Client Error: Not Found for url: "
                "https://www.pornpics.com/galleries/403429503/"
            )
        return html

    summary = backfill_album_context(
        targets=[
            ShootTarget(
                "pornpics_403429",
                "403429",
                "https://www.pornpics.com/galleries/403429503/",
            ),
            ShootTarget(
                "pornpics_59500405",
                "59500405",
                "https://www.pornpics.com/galleries/four-american-hotties-59500405/",
            ),
        ],
        fetch_html=fetch,
        pornpics_db=tmp_path / "pornpics_tags.db",
        library_db=None,
        atlas_root=tmp_path / "atlas",
        state_path=tmp_path / "state.json",
        sleep_fn=lambda _s: None,
        delay_range=(0.0, 0.0),
        update_library=False,
    )
    assert summary.blocked is False
    assert len(calls) == 2
    assert summary.done == 1

    blocked_calls: list[str] = []

    def blocked_fetch(url: str) -> str:
        blocked_calls.append(url)
        raise RuntimeError("HTTP 429 fetching https://www.pornpics.com/galleries/59500405/")

    blocked = backfill_album_context(
        targets=[
            ShootTarget(
                "pornpics_59500405",
                "59500405",
                "https://www.pornpics.com/galleries/59500405/",
            ),
            ShootTarget(
                "pornpics_111111",
                "111111",
                "https://www.pornpics.com/galleries/111111/",
            ),
        ],
        fetch_html=blocked_fetch,
        pornpics_db=tmp_path / "pornpics_tags.db",
        library_db=None,
        atlas_root=tmp_path / "atlas",
        state_path=tmp_path / "state-blocked.json",
        sleep_fn=lambda _s: None,
        delay_range=(0.0, 0.0),
        update_library=False,
    )
    assert blocked.blocked is True
    assert len(blocked_calls) == 1


def test_backfill_completion_is_per_library_destination(tmp_path: Path) -> None:
    html = (FIXTURES / "gallery_multi_channel_59500405.html").read_text(encoding="utf-8")
    url = (
        "https://www.pornpics.com/galleries/"
        "four-american-hotties-in-swimsuit-showing-off-their-sexy-booty-and-bare-legs-59500405/"
    )
    pornpics_db = tmp_path / "pornpics_tags.db"
    state_path = tmp_path / "state.json"
    fetches = {"n": 0}

    def fetch(_url: str) -> str:
        fetches["n"] += 1
        return html

    lib_a = tmp_path / "a" / "reference_library.db"
    lib_b = tmp_path / "b" / "reference_library.db"
    for db in (lib_a, lib_b):
        _shoots_db(db, [("pornpics_59500405", "shoots/pornpics_59500405", url)])

    skipped = backfill_album_context(
        targets=[ShootTarget("pornpics_59500405", "59500405", url)],
        fetch_html=fetch,
        pornpics_db=pornpics_db,
        library_db=None,
        atlas_root=tmp_path / "atlas",
        state_path=state_path,
        sleep_fn=lambda _s: None,
        delay_range=(0.0, 0.0),
        update_library=False,
    )
    assert skipped.done == 1
    later = backfill_album_context(
        targets=[ShootTarget("pornpics_59500405", "59500405", url)],
        fetch_html=fetch,
        pornpics_db=pornpics_db,
        library_db=lib_a,
        atlas_root=tmp_path / "atlas",
        state_path=state_path,
        sleep_fn=lambda _s: None,
        delay_range=(0.0, 0.0),
        update_library=True,
    )
    assert later.skipped == 0
    assert later.done == 1
    assert fetches["n"] == 2
    with sqlite3.connect(str(lib_a)) as conn:
        channel = conn.execute(
            "SELECT channel FROM shoots WHERE shoot_key='pornpics_59500405'"
        ).fetchone()[0]
    assert channel == "Adult Time"

    other_db = tmp_path / "other" / "pornpics_tags.db"
    other = backfill_album_context(
        targets=[ShootTarget("pornpics_59500405", "59500405", url)],
        fetch_html=fetch,
        pornpics_db=other_db,
        library_db=lib_a,
        atlas_root=tmp_path / "atlas",
        state_path=state_path,
        sleep_fn=lambda _s: None,
        delay_range=(0.0, 0.0),
        update_library=True,
    )
    assert other.skipped == 0
    assert fetches["n"] == 3

    empty = tmp_path / "empty" / "reference_library.db"
    _shoots_db(empty, [])
    missing = backfill_album_context(
        targets=[ShootTarget("pornpics_59500405", "59500405", url)],
        fetch_html=fetch,
        pornpics_db=pornpics_db,
        library_db=empty,
        atlas_root=tmp_path / "atlas",
        state_path=state_path,
        sleep_fn=lambda _s: None,
        delay_range=(0.0, 0.0),
        update_library=True,
        force=True,
    )
    assert missing.done == 0
    state = json.loads(state_path.read_text(encoding="utf-8"))
    libraries = state["completed"]["pornpics_59500405"]["libraries"]
    assert str(empty.resolve()) not in libraries
    retry = backfill_album_context(
        targets=[ShootTarget("pornpics_59500405", "59500405", url)],
        fetch_html=fetch,
        pornpics_db=pornpics_db,
        library_db=lib_b,
        atlas_root=tmp_path / "atlas",
        state_path=state_path,
        sleep_fn=lambda _s: None,
        delay_range=(0.0, 0.0),
        update_library=True,
    )
    assert retry.skipped == 0
    assert retry.done == 1


def test_backfill_limit_skips_completed_before_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ref = tmp_path / "ref"
    library_db = ref / "reference_library.db"
    pornpics_db = tmp_path / "pornpics_tags.db"
    url_a = "https://www.pornpics.com/galleries/111111/"
    url_b = "https://www.pornpics.com/galleries/222222/"
    _shoots_db(
        library_db,
        [
            ("pornpics_111111", "", url_a),
            ("pornpics_222222", "", url_b),
        ],
    )
    state_path = tmp_path / "state.json"
    state_path.write_text(
        json.dumps(
            {
                "completed": {
                    "pornpics_111111": {
                        "albums": {str(pornpics_db.resolve()): {"at": "2026-12-03T00:00:00Z"}},
                        "libraries": {str(library_db.resolve()): {"at": "2026-12-03T00:00:00Z"}},
                        "scrape_metas": {},
                    }
                },
                "failed": {},
            }
        ),
        encoding="utf-8",
    )
    script = _load_script(
        "backfill_pornpics_album_context_limit",
        "backfill_pornpics_album_context.py",
    )
    rc = script.main(
        [
            "--dry-run",
            "--limit",
            "1",
            "--ref-lib",
            str(ref),
            "--library-db",
            str(library_db),
            "--pornpics-db",
            str(pornpics_db),
            "--state",
            str(state_path),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "pornpics_222222" in out
    assert "pornpics_111111" not in out


def test_backfill_defaults_follow_shared_library_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from reference_studio.library import default_ref_lib_root
    from reference_studio.pornpics_taxonomy import backfill as backfill_mod

    monkeypatch.setenv("REFERENCE_LIBRARY_ROOT", str(tmp_path))
    assert backfill_mod.default_ref_lib() == default_ref_lib_root()
    assert backfill_mod.default_pornpics_db() == (
        ROOT / "data" / "pornpics" / "pornpics_tags.db"
    ).resolve()
    assert backfill_mod.default_album_backfill_state() == (
        ROOT / "data" / "pornpics" / "album_backfill_state.json"
    ).resolve()
    # Simulate a moved checkout even when pytest is running at the original path.
    checkout = tmp_path / "other-clone"
    monkeypatch.setattr(backfill_mod, "_repo_root", lambda: checkout)
    expected_db = checkout / "data" / "pornpics" / "pornpics_tags.db"
    assert backfill_mod.default_pornpics_db() == expected_db

    script = _load_script(
        "backfill_pornpics_album_context_defaults",
        "backfill_pornpics_album_context.py",
    )
    seen: dict[str, Path] = {}

    def fake_discover(*, ref_lib: Path, library_db: Path):
        seen["ref_lib"] = Path(ref_lib)
        seen["library_db"] = Path(library_db)
        return []

    monkeypatch.setattr(script, "discover_pornpics_targets", fake_discover)
    assert script.main(["--dry-run"]) == 0
    assert seen["ref_lib"].resolve() == tmp_path.resolve()
    output = capsys.readouterr().out
    assert f"library_db={tmp_path / 'reference_library.db'}" in output
    assert f"pornpics_db={expected_db}" in output


def test_full_scrape_delays_before_second_gallery_fetch(tmp_path: Path) -> None:
    scrape = _load_script("scrape_pornpics_shoots_delay", "scrape_pornpics_shoots.py")
    events: list[object] = []

    class FakeRef:
        DEFAULT_GALLERIES = [
            {
                "url": "https://www.pornpics.com/galleries/90778867/",
                "canonical_act_group": "",
                "lanes": [],
                "notes": "",
            }
        ]

        def scrape_gallery(self, _sess, _spec, *, shoots_root: Path):
            events.append("helper")
            return {"shoot_key": "pornpics_90778867", "title": "kept"}

    monkeypatch_sleep = 11.0

    def fetch(_sess, url: str) -> str:
        events.append("fetch")
        assert url.endswith("/90778867/")
        return (FIXTURES / "gallery_rachel_starr_90778867.html").read_text(encoding="utf-8")

    scrape._load_ref_media_module = lambda: FakeRef()
    scrape.fetch_gallery_html = fetch
    scrape.time.sleep = lambda seconds: events.append(("sleep", seconds))
    scrape.random.uniform = lambda _a, _b: monkeypatch_sleep
    rc = scrape.main(
        [
            "--ids",
            "90778867",
            "--shoots-root",
            str(tmp_path / "shoots"),
            "--pornpics-db",
            str(tmp_path / "pornpics_tags.db"),
            "--atlas-root",
            str(tmp_path / "atlas"),
        ]
    )
    assert rc == 0
    assert events.index("helper") < events.index(("sleep", 11.0)) < events.index("fetch")


def test_fetch_gallery_html_treats_captcha_widgets_as_blocks() -> None:
    scrape = _load_script("scrape_pornpics_shoots_captcha", "scrape_pornpics_shoots.py")

    class Resp:
        status_code = 200
        text = "<html><body><div id='g-recaptcha'></div></body></html>"

        def raise_for_status(self) -> None:
            return None

    class Sess:
        def __init__(self) -> None:
            self.headers: dict[str, str] = {}

        def get(self, _url: str, timeout: int = 20) -> Resp:
            return Resp()

    with pytest.raises(scrape.AntiBotBlockedError):
        scrape.fetch_gallery_html(Sess(), "https://www.pornpics.com/galleries/90778867/")
