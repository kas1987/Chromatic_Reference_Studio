"""CLI: build pornpics_tags.db from data/pornpics/tags_index_links.json."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from reference_studio.pornpics_taxonomy import build_from_index, export_summary_json

DEFAULT_INDEX = ROOT / "data" / "pornpics" / "tags_index_links.json"
DEFAULT_DB = ROOT / "data" / "pornpics" / "pornpics_tags.db"
DEFAULT_SUMMARY = ROOT / "data" / "pornpics" / "taxonomy_summary.json"


def main() -> None:
    parser = argparse.ArgumentParser(description="Build parsed PornPics tag taxonomy SQLite DB")
    parser.add_argument("--index", type=Path, default=DEFAULT_INDEX)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--summary", type=Path, default=DEFAULT_SUMMARY)
    args = parser.parse_args()
    if not args.index.is_file():
        raise SystemExit(f"missing index JSON: {args.index}")
    result = build_from_index(index_json=args.index, db_path=args.db)
    export_summary_json(args.db, args.summary)
    print(
        f"{result.tag_count} tags, {result.act_candidate_count} act candidates -> {result.db_path}",
        flush=True,
    )
    print(f"summary -> {args.summary}", flush=True)


if __name__ == "__main__":
    main()