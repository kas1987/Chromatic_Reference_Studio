"""Scrape PornPics galleries with External Album Context capture (Issue #23).

Respects polite rate limits (10-12s between HTML page fetches on www.pornpics.com)
and stops immediately if an HTTP 403/429/503 or CAPTCHA / anti-bot challenge appears.

On every scrape, gallery HTML is parsed for title, categories, site tags, channel,
and performer links; results are written to scrape_meta.json and upserted into
pornpics_tags.db (`external_album*`).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import random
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
    html_is_antibot_challenge,
    normalize_provenance_tags,
    parse_gallery_html,
)

PP_BASE = "https://www.pornpics.com"
HTML_DELAY_RANGE = (10.0, 12.0)
REQUEST_TIMEOUT = 20
DEFAULT_SHOOTS_ROOT = Path(r"D:\.116_Ref_Media\shoots")
DEFAULT_PORNPICS_DB = ROOT / "data" / "pornpics" / "pornpics_tags.db"
REF_MEDIA_SCRAPE = Path(r"D:\.116_Ref_Media\scripts\scrape_pornpics_shoots.py")

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0",
]

class AntiBotBlockedError(RuntimeError):
    """Raised when an endpoint presents an anti-bot or rate-limit challenge."""


def _session():
    try:
        import cloudscraper

        sess = cloudscraper.create_scraper(
            browser={"browser": "chrome", "platform": "windows", "mobile": False}
        )
    except ImportError:
        import requests

        sess = requests.Session()
    sess.headers.update(
        {
            "User-Agent": random.choice(USER_AGENTS),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate",
            "DNT": "1",
            "Connection": "keep-alive",
        }
    )
    return sess


def _load_ref_media_module():
    if not REF_MEDIA_SCRAPE.is_file():
        return None
    spec = importlib.util.spec_from_file_location(
        "ref_media_scrape_pornpics", REF_MEDIA_SCRAPE
    )
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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
    resp = session.get(url, timeout=REQUEST_TIMEOUT)
    if resp.status_code in (403, 429, 503):
        raise AntiBotBlockedError(f"HTTP {resp.status_code} fetching {url}")
    resp.raise_for_status()
    if html_is_antibot_challenge(resp.text):
        raise AntiBotBlockedError(f"Anti-bot challenge encountered on {url}")
    return resp.text


def html_after_plate_scrape(session, url: str, meta: dict[str, Any] | None) -> str:
    """Reuse HTML the plate scraper already fetched, or wait before a second GET."""
    if isinstance(meta, dict):
        cached = meta.get("gallery_html")
        if isinstance(cached, str) and cached.strip():
            return cached
    time.sleep(random.uniform(*HTML_DELAY_RANGE))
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


def _select_galleries(mod, ids_filter: set[str] | None) -> list[dict[str, Any]]:
    galleries = list(getattr(mod, "DEFAULT_GALLERIES", []) or [])
    if not ids_filter:
        return galleries
    selected: list[dict[str, Any]] = []
    for spec in galleries:
        gid = extract_gallery_id(spec["url"])
        if gid in ids_filter:
            selected.append(spec)
    missing = ids_filter - {extract_gallery_id(s["url"]) for s in selected}
    if missing:
        raise SystemExit(
            f"Unknown gallery id(s) not in DEFAULT_GALLERIES: {', '.join(sorted(missing))}"
        )
    return selected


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
        help="Fetch HTML + write album context only (no plate downloads).",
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

    ref_mod = _load_ref_media_module()
    if ref_mod is None and not args.meta_only:
        raise SystemExit(
            f"Ref_Media scrape helper missing at {REF_MEDIA_SCRAPE}; "
            "pass --meta-only or restore the helper script."
        )
    galleries = _select_galleries(ref_mod, ids_filter) if ref_mod else []
    if not galleries and ids_filter:
        # Allow ad-hoc ids even without DEFAULT_GALLERIES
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
        raise SystemExit("No galleries selected.")

    if args.dry_run:
        for spec in galleries:
            gid = extract_gallery_id(spec["url"])
            print(f"pornpics_{gid}: {spec['url']}")
        return 0

    sess = _session()
    results: list[dict[str, Any]] = []
    for idx, spec in enumerate(galleries):
        if idx > 0:
            time.sleep(random.uniform(*HTML_DELAY_RANGE))
        url = str(spec["url"]).strip()
        if args.meta_only or ref_mod is None:
            meta = scrape_gallery_meta_only(
                sess,
                spec,
                shoots_root=args.shoots_root,
                pornpics_db=args.pornpics_db,
                atlas_root=args.atlas_root,
            )
        else:
            # Full plate scrape via Ref_Media helper, then enrich album context from a
            # fresh HTML fetch already paid for inside scrape_gallery — re-parse meta.
            meta = ref_mod.scrape_gallery(sess, spec, shoots_root=args.shoots_root)
            html = html_after_plate_scrape(sess, url, meta)
            gid = extract_gallery_id(url)
            shoot_key = f"pornpics_{gid}"
            meta_path = args.shoots_root / shoot_key / "scrape_meta.json"
            meta = persist_album_context(
                html=html,
                gallery_url=url,
                shoot_key=shoot_key,
                pornpics_db=args.pornpics_db,
                atlas_root=args.atlas_root,
                meta_path=meta_path,
                existing_meta=meta,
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
