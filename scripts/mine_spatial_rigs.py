"""Pass 2 CLI: mine sharp keepers into spatial_vault.db with chromatic_router guard."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from reference_studio.library import default_ref_lib_root
from reference_studio.spatial_vault.miner import (  # noqa: E402
    DEFAULT_MIN_SHARPNESS,
    mine_spatial_rigs,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Mine sharp keepers from reference_library.db / current.db into spatial_vault.db."
    )
    parser.add_argument("--ref-media-root", type=Path, default=default_ref_lib_root())
    parser.add_argument(
        "--db", type=Path, default=None, help="Source SQLite DB (default: reference_library.db)"
    )
    parser.add_argument(
        "--vault-dir", type=Path, default=None, help="Override spatial_vault directory"
    )
    parser.add_argument("--slug", type=str, default=None)
    parser.add_argument("--shoot-key", type=str, default=None)
    parser.add_argument("--pose", type=str, default=None)
    parser.add_argument("--camera", type=str, default=None)
    parser.add_argument("--act-group", type=str, default=None)
    parser.add_argument("--min-sharpness", type=float, default=DEFAULT_MIN_SHARPNESS)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--no-render-passes", action="store_true")
    parser.add_argument("--extractor-python", type=Path, default=None)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview eligible keepers using read-only SQLite without GPU work (default)",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Run live GPU extraction. Required unless --execute is passed.",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Alias for --live.",
    )
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    live = bool(args.live or args.execute) and not args.dry_run

    report = mine_spatial_rigs(
        ref_media_root=args.ref_media_root,
        db_path=args.db,
        vault_root=args.vault_dir,
        slug=args.slug,
        shoot_key=args.shoot_key,
        pose=args.pose,
        camera=args.camera,
        act_group=args.act_group,
        min_sharpness=args.min_sharpness,
        limit=args.limit,
        batch_size=args.batch_size,
        render_passes=not args.no_render_passes,
        dry_run=not live,
        extractor_python=args.extractor_python,
    )

    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(f"[mine_spatial_rigs:{report['status']}] candidates={report['candidates_found']}")
        if "gpu_mutex" in report:
            g = report["gpu_mutex"]
            print(f"  gpu_mutex: idle={g['is_idle']} holder={g['holder']} ({g['reason']})")
        for c in report["candidates"][:10]:
            print(
                f"  - {c['rig_stem']} | bucket={c['interaction_bucket']} | pose={c['pose']} | sha={c['sha256'][:10]}"
            )
    return 2 if report["status"] == "blocked_gpu_busy" else 0


if __name__ == "__main__":
    raise SystemExit(main())
