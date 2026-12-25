"""Pass 3 CLI: validate & ingest a 4D sequence clip directory into spatial_vault.db."""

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
from reference_studio.spatial_vault.sequences_4d import (  # noqa: E402
    DEFAULT_MAX_KEYFRAMES,
    ingest_4d_clip_dir,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate & register a 4D clip (motion_manifest.json + smpl_trajectory.npz + keyframes_glb/)."
    )
    parser.add_argument(
        "--clip-dir", type=Path, required=True, help="Directory containing 4D clip artifacts"
    )
    parser.add_argument("--ref-media-root", type=Path, default=default_ref_lib_root())
    parser.add_argument("--vault-dir", type=Path, default=None)
    parser.add_argument("--max-keyframes", type=int, default=DEFAULT_MAX_KEYFRAMES)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)

    report = ingest_4d_clip_dir(
        args.clip_dir,
        ref_media_root=args.ref_media_root,
        vault_root=args.vault_dir,
        max_keyframes=args.max_keyframes,
        dry_run=args.dry_run,
    )
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        mode = "DRY-RUN" if report["dry_run"] else "APPLIED"
        print(
            f"[ingest_4d_sequence:{mode}] seq_id={report['seq_id']} "
            f"frames={report['total_frames']}@{report['fps']}fps "
            f"keyframes={report['keyframes_registered']} "
            f"skipped_cap={report['keyframes_skipped_over_cap']} "
            f"rejected_clay={len(report['keyframes_rejected_clay'])}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
