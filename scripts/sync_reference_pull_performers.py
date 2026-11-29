"""Sync reference-pull performer roster into pornpics_tags.db (tier=reference_pull)."""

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

DEFAULT_MANIFEST = ROOT / "data" / "pornpics" / "reference_pull_performers.json"
DEFAULT_DB = ROOT / "data" / "pornpics" / "pornpics_tags.db"
DEFAULT_EXPORT = ROOT / "data" / "pornpics" / "reference_pull_performers_db.json"


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync reference-pull performers")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--export", type=Path, default=DEFAULT_EXPORT)
    parser.add_argument("--write-atlas-manifest", action="store_true")
    args = parser.parse_args()
    if not args.manifest.is_file():
        raise SystemExit(f"missing manifest: {args.manifest}")
    if args.write_atlas_manifest:
        manifest = load_gold_manifest(args.manifest)
        atlas_root = Path(str(manifest.get("atlas_root") or DEFAULT_ATLAS_ROOT))
        enriched = enrich_performers_with_atlas(manifest["performers"], atlas_root=atlas_root)
        write_atlas_back_to_manifest(args.manifest, enriched)
    result = sync_gold_roster(manifest_json=args.manifest, db_path=args.db)
    export_gold_json(args.db, args.export, tier="reference_pull")
    print(f"{result.performer_count} reference_pull -> {result.db_path}", flush=True)
    print(f"export -> {args.export}", flush=True)


if __name__ == "__main__":
    main()