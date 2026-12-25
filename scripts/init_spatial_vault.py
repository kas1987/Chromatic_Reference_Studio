"""Initialize D:\\.116_Ref_Media\\spatial_vault\\ and import existing rigs & passes."""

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
from reference_studio.spatial_vault import (  # noqa: E402
    DEFAULT_DHASH_THRESHOLD,
    import_existing_assets,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Initialize spatial_vault.db and import existing 3D rigs & rendered passes."
    )
    parser.add_argument(
        "--ref-media-root",
        type=Path,
        default=default_ref_lib_root(),
        help="Path to D:\\.116_Ref_Media (default: REFERENCE_LIBRARY_ROOT or D:\\.116_Ref_Media).",
    )
    parser.add_argument(
        "--vault-dir",
        type=Path,
        default=None,
        help="Optional override for spatial_vault directory (default: <ref-media-root>/spatial_vault).",
    )
    parser.add_argument(
        "--dedup-threshold",
        type=int,
        default=DEFAULT_DHASH_THRESHOLD,
        help=f"Max Hamming distance treated as duplicate for extracted rigs (default: {DEFAULT_DHASH_THRESHOLD}).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and report what would be imported without writing files or DB rows.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit full structured JSON report.",
    )
    args = parser.parse_args(argv)

    report = import_existing_assets(
        args.ref_media_root,
        vault_root=args.vault_dir,
        dry_run=args.dry_run,
        dedup_threshold=args.dedup_threshold,
    )

    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        mode = "DRY-RUN" if report["dry_run"] else "APPLIED"
        print(f"[spatial_vault:{mode}] root={report['vault_root']}")
        print(
            f"  rigs: discovered={report['rigs_discovered']} verified={report['rigs_verified']} "
            f"inserted={report['rigs_inserted']} updated={report['rigs_updated']}"
        )
        print(
            f"  passes: discovered={report['passes_discovered']} "
            f"inserted={report['passes_inserted']} updated={report['passes_updated']} "
            f"skipped_dup={len(report['passes_skipped_duplicate'])}"
        )
        print(f"  files_copied={report['files_copied']}")
        if report["rigs_unverified"]:
            print(f"  unverified_rigs={len(report['rigs_unverified'])}")
        if "ledger_summary" in report:
            s = report["ledger_summary"]
            print(
                f"  db={s['db_path']} (wal={s['journal_mode']}) "
                f"total_rigs={s['rigs_total']} total_passes={s['passes_total']}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
