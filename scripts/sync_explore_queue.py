"""Load data/pornpics/explore_queue.json into pornpics_tags.db (explore_item table)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from reference_studio.pornpics_taxonomy.explore import sync_explore_queue

DEFAULT_MANIFEST = ROOT / "data" / "pornpics" / "explore_queue.json"
DEFAULT_DB = ROOT / "data" / "pornpics" / "pornpics_tags.db"


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync explore queue into SQLite")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args()
    if not args.manifest.is_file():
        raise SystemExit(f"missing manifest: {args.manifest}")
    result = sync_explore_queue(manifest_json=args.manifest, db_path=args.db)
    print(f"{result.item_count} explore items -> {result.db_path}", flush=True)


if __name__ == "__main__":
    main()