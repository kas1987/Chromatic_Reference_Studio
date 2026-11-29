"""Report Gold + reference_pull rosters vs Atlas folders and reference_library.db."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from reference_studio.pornpics_taxonomy.atlas import DEFAULT_ATLAS_ROOT

REF_DB = Path(r"D:\.000_AI_Studio_Lib\media\reference-library\reference_library.db")
IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
DEFAULT_OUT = ROOT / "data" / "pornpics" / "roster_atlas_reflib_coverage.md"


def count_atlas_images(slug: str, atlas_root: Path) -> int:
    folder = atlas_root / slug
    if not folder.is_dir():
        return 0
    total = 0
    for dirpath, _, filenames in os.walk(folder, onerror=lambda _e: None):
        for name in filenames:
            if Path(name).suffix.lower() in IMG_EXTS:
                total += 1
    return total


def ref_lib_stats(conn: sqlite3.Connection, slug: str) -> tuple[int, int, str]:
    """Return (distinct_sha, shoot_count, act_summary)."""
    if not slug:
        return 0, 0, "—"
    sha = conn.execute(
        "SELECT COUNT(DISTINCT sha256) FROM shoot_plates WHERE atlas_profile=?",
        (slug,),
    ).fetchone()[0]
    shoots = conn.execute(
        """
        SELECT COUNT(DISTINCT sp.shoot_key)
        FROM shoot_plates sp WHERE sp.atlas_profile=?
        """,
        (slug,),
    ).fetchone()[0]
    acts = conn.execute(
        """
        SELECT sp.act_group, COUNT(DISTINCT sp.sha256) AS n
        FROM shoot_plates sp
        WHERE sp.atlas_profile=?
        GROUP BY sp.act_group ORDER BY n DESC
        """,
        (slug,),
    ).fetchall()
    act_summary = ", ".join(f"{a}:{n}" for a, n in acts) if acts else "—"
    return int(sha), int(shoots), act_summary


def load_manifest(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    tier = str(data.get("tier") or "gold")
    rows = []
    for p in data.get("performers", []):
        rows.append(
            {
                "tier": tier,
                "name": p.get("display_name") or p.get("slug"),
                "slug_pp": p.get("slug"),
                "atlas_profile": p.get("atlas_profile"),
            }
        )
    return rows


def render_md(rows: list[dict], atlas_root: Path) -> str:
    conn = sqlite3.connect(REF_DB)
    lines = [
        "# Roster → Atlas → Reference Library coverage",
        "",
        f"- **Generated (UTC):** `{datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}`",
        f"- **Atlas root:** `{atlas_root}`",
        f"- **Reference DB:** `{REF_DB}`",
        "",
        "Ref-lib **plates** = distinct `shoot_plates.sha256` with `atlas_profile` set. "
        "Atlas **images** = raster count under the profile tree (mostly `media/images/sources/pornpics`).",
        "",
        "| Tier | Performer | Atlas slug | Atlas images | Ref-lib plates | Shoots | Acts (ref lib) |",
        "|---|---|---:|---:|---:|---:|---|",
    ]
    for r in sorted(rows, key=lambda x: (x["tier"], x["name"].lower())):
        slug = r["atlas_profile"] or ""
        atlas_n = count_atlas_images(slug, atlas_root) if slug else 0
        plates, shoots, acts = ref_lib_stats(conn, slug) if slug else (0, 0, "—")
        atlas_cell = f"`{slug}`" if slug else "*(none)*"
        lines.append(
            f"| `{r['tier']}` | {r['name']} | {atlas_cell} | {atlas_n if slug else '—'} | "
            f"{plates if slug else '—'} | {shoots if slug else '—'} | {acts if slug else '—'} |"
        )
    lines.extend(
        [
            "",
            "Regenerate:",
            "",
            "```powershell",
            "python scripts/report_roster_reflib_coverage.py",
            "```",
            "",
        ]
    )
    conn.close()
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--atlas-root", type=Path, default=DEFAULT_ATLAS_ROOT)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    rows = load_manifest(ROOT / "data/pornpics/gold_performers.json")
    rows += load_manifest(ROOT / "data/pornpics/reference_pull_performers.json")
    args.out.write_text(render_md(rows, args.atlas_root), encoding="utf-8")
    print(f"wrote {args.out} ({len(rows)} roster rows)", flush=True)


if __name__ == "__main__":
    main()