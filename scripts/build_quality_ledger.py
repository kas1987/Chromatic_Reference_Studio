"""Build the P0 CPU quality ledger for live .116 plates. Read-only on DBs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from reference_studio.library import default_ref_lib_root  # noqa: E402
from reference_studio.quality import build_quality_ledger  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CPU quality ledger for Reference Library plates.")
    parser.add_argument("--ref-lib", type=Path, default=None)
    parser.add_argument("--library-db", type=Path, default=None)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=ROOT / "reports" / "2026-12-19-quality-identity-tags",
    )
    args = parser.parse_args(argv)
    ref_lib = args.ref_lib if args.ref_lib is not None else default_ref_lib_root()
    summary = build_quality_ledger(
        ref_lib=ref_lib,
        library_db=args.library_db,
        out_dir=args.out_dir,
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
