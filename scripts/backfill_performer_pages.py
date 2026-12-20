"""Metadata-only performer-page observation capture. Stops on anti-bot."""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from reference_studio.pornpics_taxonomy.backfill import default_pornpics_db  # noqa: E402
from reference_studio.pornpics_taxonomy.http import (  # noqa: E402
    AntiBotBlockedError,
    fetch_html,
    html_delay_seconds,
    polite_session,
)
from reference_studio.pornpics_taxonomy.performer import parse_performer_html  # noqa: E402
from reference_studio.pornpics_taxonomy.performer_store import (  # noqa: E402
    upsert_performer_observations,
)


def discover_performer_urls(db_path: Path) -> list[tuple[str, str]]:
    conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        rows = conn.execute(
            """
            SELECT DISTINCT pornpics_slug, profile_url
            FROM external_album_performer
            WHERE TRIM(COALESCE(pornpics_slug, '')) != ''
            ORDER BY pornpics_slug
            """
        ).fetchall()
    finally:
        conn.close()
    out: list[tuple[str, str]] = []
    for slug, url in rows:
        slug_s = str(slug)
        url_s = str(url or "").strip() or f"https://www.pornpics.com/pornstars/{slug_s}/"
        out.append((slug_s, url_s))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Capture performer-page metadata observations.")
    parser.add_argument("--pornpics-db", type=Path, default=None)
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args(argv)
    db_path = args.pornpics_db if args.pornpics_db is not None else default_pornpics_db()
    targets = discover_performer_urls(db_path)
    if args.limit > 0:
        targets = targets[: args.limit]
    sess = polite_session()
    done = 0
    failed = 0
    consecutive_fail = 0
    for idx, (slug, url) in enumerate(targets):
        if idx > 0:
            time.sleep(html_delay_seconds())
        try:
            html = fetch_html(sess, url)
            parsed = parse_performer_html(html, profile_url=url)
            n = upsert_performer_observations(
                db_path=db_path, parsed=parsed, pornpics_slug=slug
            )
            done += 1
            consecutive_fail = 0
            print(f"[{idx + 1}/{len(targets)}] {slug} observations={n} categories={parsed.categories}", flush=True)
        except AntiBotBlockedError as exc:
            print(f"BLOCKED {slug}: {exc}", flush=True)
            return 3
        except Exception as exc:  # noqa: BLE001
            failed += 1
            consecutive_fail += 1
            print(f"FAIL {slug}: {exc}", flush=True)
            if consecutive_fail >= 3:
                print("STOP consecutive performer parse/fetch failures", flush=True)
                return 1
    print(f"DONE performer_pages done={done} failed={failed} total={len(targets)}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
