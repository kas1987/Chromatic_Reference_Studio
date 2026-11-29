"""Sync data/pornpics/gold_performers.json into pornpics_tags.db (gold_performer table)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from reference_studio.pornpics_taxonomy.atlas import (
    DEFAULT_ATLAS_ROOT,
    enrich_performers_with_atlas,
)
from reference_studio.pornpics_taxonomy.gold import (
    export_gold_json,
    load_gold_manifest,
    sync_gold_roster,
    write_atlas_back_to_manifest,
)

DEFAULT_MANIFEST = ROOT / "data" / "pornpics" / "gold_performers.json"
DEFAULT_DB = ROOT / "data" / "pornpics" / "pornpics_tags.db"
DEFAULT_EXPORT = ROOT / "data" / "pornpics" / "gold_performers_db.json"


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync Gold/Favorited performer roster into SQLite")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--export", type=Path, default=DEFAULT_EXPORT)
    parser.add_argument(
        "--write-atlas-manifest",
        action="store_true",
        help="Write resolved atlas_profile fields back into gold_performers.json",
    )
    args = parser.parse_args()
    if not args.manifest.is_file():
        raise SystemExit(f"missing manifest: {args.manifest}")
    if args.write_atlas_manifest:
        manifest = load_gold_manifest(args.manifest)
        atlas_root = Path(str(manifest.get("atlas_root") or DEFAULT_ATLAS_ROOT))
        enriched = enrich_performers_with_atlas(manifest["performers"], atlas_root=atlas_root)
        write_atlas_back_to_manifest(args.manifest, enriched)
    result = sync_gold_roster(manifest_json=args.manifest, db_path=args.db)
    export_gold_json(args.db, args.export, tier="gold")
    print(
        f"{result.performer_count} gold ({result.tier}) performers -> {result.db_path}",
        flush=True,
    )
    print(f"export -> {args.export}", flush=True)


if __name__ == "__main__":
    main()