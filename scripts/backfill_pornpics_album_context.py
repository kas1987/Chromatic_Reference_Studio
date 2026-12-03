"""Resumable rate-limited backfill of External Album Context for all pornpics_* shoots.

Populates pornpics_tags.db external_album* tables and updates shoots provenance in
reference_library.db without rewriting plate files or mutating Machine/Training Acts.
Does NOT run `organize --apply` file moves.
"""

from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from reference_studio.library import default_ref_lib_root  # noqa: E402
from reference_studio.pornpics_taxonomy.atlas import DEFAULT_ATLAS_ROOT  # noqa: E402
from reference_studio.pornpics_taxonomy.backfill import (  # noqa: E402
    HTML_DELAY_RANGE,
    backfill_album_context,
    default_album_backfill_state,
    default_pornpics_db,
    discover_pornpics_targets,
    filter_completed_targets,
    snapshot_plate_acts,
)

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0",
]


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
            "DNT": "1",
            "Connection": "keep-alive",
            "Referer": "https://www.pornpics.com/",
        }
    )
    return sess


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Backfill PornPics external album context for Reference Library shoots."
    )
    parser.add_argument("--ref-lib", type=Path, default=None)
    parser.add_argument(
        "--library-db",
        type=Path,
        default=None,
        help="Defaults to <ref-lib>/reference_library.db",
    )
    parser.add_argument("--pornpics-db", type=Path, default=None)
    parser.add_argument("--atlas-root", type=Path, default=DEFAULT_ATLAS_ROOT)
    parser.add_argument("--state", type=Path, default=None)
    parser.add_argument("--force", action="store_true", help="Re-fetch completed shoots.")
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Process at most N pending shoots (0 = all).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List discovered targets without fetching.",
    )
    parser.add_argument(
        "--skip-library-update",
        action="store_true",
        help="Only write pornpics_tags.db / scrape_meta (no shoots UPDATE).",
    )
    args = parser.parse_args(argv)

    ref_lib = args.ref_lib if args.ref_lib is not None else default_ref_lib_root()
    pornpics_db = args.pornpics_db if args.pornpics_db is not None else default_pornpics_db()
    state_path = args.state if args.state is not None else default_album_backfill_state()
    library_db = args.library_db or (ref_lib / "reference_library.db")
    update_library = not args.skip_library_update
    targets = discover_pornpics_targets(ref_lib=ref_lib, library_db=library_db)
    targets = filter_completed_targets(
        targets,
        state_path=state_path,
        pornpics_db=pornpics_db,
        library_db=library_db,
        update_library=update_library,
        update_scrape_meta=True,
        force=args.force,
    )
    if args.limit and args.limit > 0:
        targets = targets[: args.limit]

    print(f"discovered={len(targets)} library_db={library_db} pornpics_db={pornpics_db}")
    if args.dry_run:
        for t in targets:
            print(f"  {t.shoot_key} -> {t.external_url}")
        return 0

    before_acts = snapshot_plate_acts(library_db) if library_db.is_file() else {}
    sess = _session()

    def fetch_html(url: str) -> str:
        resp = sess.get(url, timeout=20)
        if resp.status_code in (403, 429, 503):
            raise RuntimeError(f"HTTP {resp.status_code} fetching {url}")
        resp.raise_for_status()
        return resp.text

    summary = backfill_album_context(
        targets=targets,
        fetch_html=fetch_html,
        pornpics_db=pornpics_db,
        library_db=None if args.skip_library_update else library_db,
        atlas_root=args.atlas_root,
        state_path=state_path,
        delay_range=HTML_DELAY_RANGE,
        force=args.force,
        update_library=update_library,
        update_scrape_meta=True,
    )

    after_acts = snapshot_plate_acts(library_db) if library_db.is_file() else {}
    if before_acts != after_acts:
        changed = [
            key
            for key in sorted(set(before_acts) | set(after_acts))
            if before_acts.get(key) != after_acts.get(key)
        ]
        print(
            f"ERROR plate act mutation detected ({len(changed)} rows); "
            "backfill must never change Machine/Training Acts",
            flush=True,
        )
        for key in changed[:20]:
            print(f"  {key}: {before_acts.get(key)!r} -> {after_acts.get(key)!r}")
        return 2

    print(
        f"DONE total={summary.total} done={summary.done} skipped={summary.skipped} "
        f"failed={summary.failed} blocked={summary.blocked}",
        flush=True,
    )
    for err in summary.errors[:20]:
        print(f"  error: {err}", flush=True)
    if summary.blocked:
        return 3
    if summary.failed:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
