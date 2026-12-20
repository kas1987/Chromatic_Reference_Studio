"""Scrape PornPics galleries with External Album Context capture (Issue #23).

Respects polite rate limits (10-12s between HTML page fetches on www.pornpics.com)
and stops immediately if an HTTP 403/429/503 or CAPTCHA / anti-bot challenge appears.

On every scrape, gallery HTML is parsed for title, categories, site tags, channel,
and performer links; results are written to scrape_meta.json and upserted into
pornpics_tags.db (`external_album*`).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from reference_studio.pornpics_taxonomy.album import upsert_external_album  # noqa: E402
from reference_studio.pornpics_taxonomy.atlas import DEFAULT_ATLAS_ROOT  # noqa: E402
from reference_studio.pornpics_taxonomy.gallery import (  # noqa: E402
    external_tags_for_provenance,
    extract_gallery_id,
    extract_title,
    normalize_provenance_tags,
    parse_gallery_html,
)
from reference_studio.pornpics_taxonomy.http import (  # noqa: E402
    AntiBotBlockedError,
    fetch_html,
    html_delay_seconds,
    polite_session,
)

PP_BASE = "https://www.pornpics.com"
REQUEST_TIMEOUT = 20
DEFAULT_SHOOTS_ROOT = Path(r"D:\.116_Ref_Media\shoots")
DEFAULT_PORNPICS_DB = ROOT / "data" / "pornpics" / "pornpics_tags.db"


def _session():
    return polite_session()


def album_fields_from_html(html: str, gallery_url: str) -> dict[str, Any]:
    """Parse album context used by scrape_meta and pornpics_tags.db."""
    parsed = parse_gallery_html(html, gallery_url=gallery_url)
    tags = external_tags_for_provenance(parsed)
    return {
        "parsed": parsed,
        "meta": {
            "title": parsed.external_title,
            "channel": parsed.channel,
            "channels": list(parsed.channels),
            "categories": normalize_provenance_tags(list(parsed.categories)),
            "tags": normalize_provenance_tags(list(parsed.tags)),
            "external_tags": tags,
            "rating_pct": parsed.rating_pct,
            "views": parsed.views,
            "performers": [
                {
                    "display_name": p.display_name,
                    "pornpics_slug": p.pornpics_slug,
                    "profile_url": p.profile_url,
                }
                for p in parsed.performers
            ],
        },
    }


def persist_album_context(
    *,
    html: str,
    gallery_url: str,
    shoot_key: str,
    pornpics_db: Path,
    atlas_root: Path = DEFAULT_ATLAS_ROOT,
    meta_path: Path | None = None,
    existing_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Upsert external_album* rows and merge album fields into scrape_meta."""
    packed = album_fields_from_html(html, gallery_url)
    parsed = packed["parsed"]
    upsert_external_album(
        db_path=pornpics_db,
        parsed=parsed,
        shoot_key=shoot_key,
        atlas_root=atlas_root,
        written_by="scrape_pornpics_shoots",
        source_evidence=gallery_url,
    )
    merged = dict(existing_meta or {})
    merged.update(
        {
            "source": "pornpics",
            "gallery_id": int(parsed.gallery_id)
            if parsed.gallery_id.isdigit()
            else parsed.gallery_id,
            "shoot_key": shoot_key,
            "url": gallery_url,
            **packed["meta"],
        }
    )
    if meta_path is not None:
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = meta_path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(merged, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        tmp.replace(meta_path)
    return merged


def fetch_gallery_html(session, url: str) -> str:
    session.headers.update({"Referer": f"{PP_BASE}/"})
    try:
        return fetch_html(session, url, timeout=REQUEST_TIMEOUT)
    except AntiBotBlockedError:
        raise


def html_after_plate_scrape(session, url: str, meta: dict[str, Any] | None) -> str:
    """Always re-fetch; never persist or reuse raw gallery HTML."""
    del meta
    time.sleep(html_delay_seconds())
    return fetch_gallery_html(session, url)


def scrape_gallery_meta_only(
    session,
    spec: dict[str, Any],
    *,
    shoots_root: Path,
    pornpics_db: Path,
    atlas_root: Path,
) -> dict[str, Any]:
    url = str(spec["url"]).strip()
    gid = extract_gallery_id(url)
    shoot_key = f"pornpics_{gid}"
    shoot_dir = shoots_root / shoot_key
    meta_path = shoot_dir / "scrape_meta.json"
    html = fetch_gallery_html(session, url)
    existing: dict[str, Any] = {}
    if meta_path.is_file():
        try:
            loaded = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError):
            existing = {}
    existing.setdefault("canonical_act_group", str(spec.get("canonical_act_group") or ""))
    existing.setdefault("lanes", list(spec.get("lanes") or []))
    existing.setdefault("notes", str(spec.get("notes") or ""))
    # Keep a non-empty title even if parse somehow fails
    existing.setdefault("title", extract_title(html, fallback=shoot_key))
    return persist_album_context(
        html=html,
        gallery_url=url,
        shoot_key=shoot_key,
        pornpics_db=pornpics_db,
        atlas_root=atlas_root,
        meta_path=meta_path,
        existing_meta=existing,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scrape PornPics galleries and capture External Album Context."
    )
    parser.add_argument("--shoots-root", type=Path, default=DEFAULT_SHOOTS_ROOT)
    parser.add_argument("--pornpics-db", type=Path, default=DEFAULT_PORNPICS_DB)
    parser.add_argument("--atlas-root", type=Path, default=DEFAULT_ATLAS_ROOT)
    parser.add_argument(
        "--meta-only",
        action="store_true",
        default=True,
        help="Fetch HTML + write album context only (no plate downloads).",
    )
    parser.add_argument(
        "--download",
        action="store_true",
        help="HOLD: live plate downloads stay disabled until #15 prerequisites ship.",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--ids",
        metavar="ID",
        nargs="*",
        help="Only scrape these numeric gallery ids.",
    )
    args = parser.parse_args(argv)
    ids_filter = {str(x).strip() for x in args.ids} if args.ids else None

    if args.download:
        raise SystemExit(
            "Live gallery downloads are HOLD until #15 prerequisites ship. "
            "Use --meta-only for metadata GETs."
        )
    galleries = []
    if ids_filter:
        galleries = [
            {
                "url": f"https://www.pornpics.com/galleries/{gid}/",
                "canonical_act_group": "",
                "lanes": [],
                "notes": "",
            }
            for gid in sorted(ids_filter)
        ]
    if not galleries:
        raise SystemExit("No galleries selected. Pass --ids for metadata-only fetches.")

    if args.dry_run:
        for spec in galleries:
            gid = extract_gallery_id(spec["url"])
            print(f"pornpics_{gid}: {spec['url']}")
        return 0

    sess = _session()
    results: list[dict[str, Any]] = []
    for idx, spec in enumerate(galleries):
        if idx > 0:
            time.sleep(html_delay_seconds())
        meta = scrape_gallery_meta_only(
            sess,
            spec,
            shoots_root=args.shoots_root,
            pornpics_db=args.pornpics_db,
            atlas_root=args.atlas_root,
        )
        results.append(meta)
        print(
            f"[{idx + 1}/{len(galleries)}] {meta.get('shoot_key')} "
            f"channel={meta.get('channel')!r} tags={len(meta.get('external_tags') or [])} "
            f"title={meta.get('title')!r}",
            flush=True,
        )

    print(f"DONE galleries={len(results)} pornpics_db={args.pornpics_db}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
