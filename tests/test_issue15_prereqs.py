from __future__ import annotations

import ast
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from reference_studio.cli import main as cli_main  # noqa: E402
from reference_studio.ingest import ingest_shoot_directory  # noqa: E402
from reference_studio.pornpics_taxonomy.album import upsert_external_album  # noqa: E402
from reference_studio.pornpics_taxonomy.categories import (  # noqa: E402
    crosswalk_category_to_facet,
    list_category_buckets,
)
from reference_studio.pornpics_taxonomy.gallery import parse_gallery_html  # noqa: E402
from reference_studio.pornpics_taxonomy.http import (  # noqa: E402
    CDN_DELAY_RANGE,
    HTML_DELAY_RANGE,
    AntiBotBlockedError,
    fetch_html,
    polite_session,
)
from reference_studio.pornpics_taxonomy.performer import parse_performer_html  # noqa: E402
from reference_studio.pornpics_taxonomy.store import SCHEMA as TAG_SCHEMA  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pornpics"


def test_live_tags_label_parses_eight_tags_and_stats() -> None:
    html = (FIXTURES / "gallery_live_tags_label.html").read_text(encoding="utf-8")
    parsed = parse_gallery_html(
        html, gallery_url="https://www.pornpics.com/galleries/live-tags-label-11111111/"
    )
    assert parsed.tags == [
        "bukkake",
        "blowbang",
        "cumshot",
        "facial",
        "pornstar",
        "milf",
        "brunette",
        "big-tits",
    ]
    assert parsed.categories == ["blowjob", "big-tits"]
    assert parsed.rating_pct == 87
    assert parsed.views == 12345


def test_legacy_tags_list_fixture_still_parses() -> None:
    html = (FIXTURES / "gallery_rachel_starr_90778867.html").read_text(encoding="utf-8")
    parsed = parse_gallery_html(
        html,
        gallery_url="https://www.pornpics.com/galleries/rachel-starr-90778867/",
    )
    assert parsed.tags == ["bukkake", "blowbang", "cumshot"]
    assert parsed.views == 123456


def test_performer_page_captures_label_value_and_categories() -> None:
    html = (FIXTURES / "performer_evita_lima.html").read_text(encoding="utf-8")
    parsed = parse_performer_html(
        html, profile_url="https://www.pornpics.com/pornstars/evita-lima/"
    )
    labels = {row.label: row.value for row in parsed.observations}
    assert labels["Weight"] == "59 kg"
    assert labels["Measurements"] == "35D-25-37"
    assert parsed.categories == ["Big Tits", "Brunette", "Latina"]


def test_live_performer_page_item_content_wrapper() -> None:
    html = (FIXTURES / "performer_evita_lima_live.html").read_text(encoding="utf-8")
    parsed = parse_performer_html(
        html, profile_url="https://www.pornpics.com/pornstars/evita-lima/"
    )
    labels = {row.label: row.value for row in parsed.observations}
    assert labels["Height"] == "170 cm"
    assert labels["Weight"] == "59 kg"
    assert parsed.categories == ["Big Tits", "Brunette", "Milf", "Natural Tits"]
    doubled = parse_performer_html(
        html + html, profile_url="https://www.pornpics.com/pornstars/evita-lima/"
    )
    assert [row.label for row in doubled.observations] == [
        row.label for row in parsed.observations
    ]


def test_category_buckets_are_queryable_and_do_not_lock_acts(tmp_path: Path) -> None:
    db = tmp_path / "pornpics_tags.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(TAG_SCHEMA)
    conn.close()
    html = (FIXTURES / "gallery_live_tags_label.html").read_text(encoding="utf-8")
    parsed = parse_gallery_html(
        html, gallery_url="https://www.pornpics.com/galleries/live-tags-label-11111111/"
    )
    upsert_external_album(db_path=db, parsed=parsed, shoot_key="pornpics_11111111")
    buckets = list_category_buckets(db)
    slugs = {row["slug"] for row in buckets}
    assert slugs == {"blowjob", "big-tits"}
    hint = crosswalk_category_to_facet("blowjob")
    assert hint == {"facet": "actions", "value": "blowjob"}
    conn = sqlite3.connect(str(db))
    kinds = {
        row[0]
        for row in conn.execute("SELECT DISTINCT tag_kind FROM external_album_tag")
    }
    conn.close()
    assert kinds == {"category", "tag"}


def test_plain_requests_session_and_delay_windows() -> None:
    sess = polite_session()
    assert sess.__class__.__module__.startswith("requests")
    assert HTML_DELAY_RANGE == (10.0, 12.0)
    assert CDN_DELAY_RANGE == (0.4, 0.75)
    source = (ROOT / "scripts" / "backfill_pornpics_album_context.py").read_text(encoding="utf-8")
    scrape = (ROOT / "scripts" / "scrape_pornpics_shoots.py").read_text(encoding="utf-8")
    assert "cloudscraper" not in source
    assert "cloudscraper" not in scrape
    assert "r.jina.ai" not in source
    tree = ast.parse(source)
    assert tree is not None


@pytest.mark.parametrize("status", [403, 429, 503])
def test_fetch_html_stops_on_antibot_status(status: int) -> None:
    class _Resp:
        status_code = status
        text = "nope"

        def raise_for_status(self) -> None:
            raise AssertionError("should recognize the block before raise_for_status")

    class _Sess:
        def get(self, url: str, timeout: int = 20):
            return _Resp()

    with pytest.raises(AntiBotBlockedError) as exc:
        fetch_html(_Sess(), "https://www.pornpics.com/galleries/1/")
    assert exc.value.status_code == status


def test_fetch_html_stops_on_challenge_even_with_gallery_markup() -> None:
    class _Resp:
        status_code = 200
        text = '<div class="gallery-info"></div><div class="cf-turnstile"></div>'

        def raise_for_status(self) -> None:
            pass

    class _Sess:
        def get(self, url: str, timeout: int = 20):
            return _Resp()

    with pytest.raises(AntiBotBlockedError, match="challenge"):
        fetch_html(_Sess(), "https://www.pornpics.com/galleries/1/")


def test_ingest_writes_reference_library_not_reference_shoots(tmp_path: Path) -> None:
    ref = tmp_path / "lib"
    plate = ref / "shoots" / "pornpics_11111111" / "plates" / "001.jpg"
    plate.parent.mkdir(parents=True)
    from PIL import Image

    Image.new("RGB", (32, 48), (9, 8, 7)).save(plate, format="JPEG")
    (plate.parent.parent / "scrape_meta.json").write_text(
        '{"gallery_id": 11111111, "title": "t", "url": "https://example.test/"}',
        encoding="utf-8",
    )
    db = ref / "reference_library.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE shoots (
            album_id INTEGER PRIMARY KEY, shoot_key TEXT NOT NULL, title TEXT, status TEXT,
            photo_count INTEGER, plates_on_disk INTEGER, canonical_act_group TEXT,
            lanes_json TEXT, local_path TEXT, notes TEXT, source TEXT,
            external_gallery_id TEXT, external_url TEXT, channel TEXT, external_tags_json TEXT
        );
        CREATE TABLE shoot_plates (
            id TEXT PRIMARY KEY, canonical_slug TEXT, album_id INTEGER, shoot_key TEXT,
            act_group TEXT, visual_act TEXT, plate_file TEXT, pose_file TEXT, depth_file TEXT,
            outline_file TEXT, sha256 TEXT, width INTEGER, height INTEGER, atlas_profile TEXT,
            catalog_file TEXT, axes_json TEXT, tags_json TEXT
        );
        """
    )
    conn.close()
    retired = tmp_path / "reference_shoots.db"
    assert cli_main([
        "ingest-shoot", "pornpics_11111111", "--ref-lib", str(ref),
        "--library-db", str(db), "--atlas-profile", "rachel_starr",
    ]) == 0
    conn = sqlite3.connect(str(db))
    assert conn.execute("SELECT COUNT(*) FROM shoot_plates").fetchone()[0] == 1
    conn.close()
    assert not retired.exists()

    Image.new("RGB", (32, 48), (1, 2, 3)).save(plate, format="JPEG")
    with pytest.raises(ValueError, match="different bytes"):
        ingest_shoot_directory(ref_lib=ref, library_db=db, shoot_key="pornpics_11111111")


def test_ingest_rejects_explicit_retired_database(tmp_path: Path) -> None:
    retired = tmp_path / "reference_shoots.db"
    retired.write_bytes(b"retired database fixture")
    before = retired.read_bytes()
    with pytest.raises(ValueError, match="retired reference_shoots.db"):
        ingest_shoot_directory(
            ref_lib=tmp_path, library_db=retired, shoot_key="pornpics_11111111"
        )
    assert retired.read_bytes() == before
