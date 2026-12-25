"""Mine a lane_review comma line into a plate record beside the parent still.

Dry-run prints the plan. ``--apply`` writes ``<stem>.plate.json`` and does not
move photos, delete ``.txt`` files, or call a vision model.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .acts import CANONICAL_ACTS, normalize_act_bucket
from .audit import _resolve_atlas_root
from .path_guard import safe_child, safe_output_path
from .profile_filing import IMAGE_EXTS, LANE_REVIEW, STAGE_REL, _atomic_write_json

SHOT_WORDS = ("close-up", "upper body", "full body")
VIEW_WORDS = ("looking at viewer", "from side", "looking back", "from above")
WRITTEN_BY = "reference_studio.mine_profile"


@dataclass
class MineItem:
    rel_path: str
    status: str
    fine_act: str = ""
    act_group: str = ""
    framing: str = ""
    source_evidence: str = ""
    reason: str = ""


def default_crosswalk_path() -> Path:
    anchor = Path(__file__).resolve().anchor or "D:\\"
    return (
        Path(anchor)
        / ".102_Chromatic_Tele"
        / ".70_NSFW_Pipeline"
        / ".01_Taxonomy"
        / "contracts"
        / "image_act_crosswalk_v2.json"
    )


def load_visual_acts(crosswalk_path: Path) -> dict[str, list[str]]:
    payload = json.loads(crosswalk_path.read_text(encoding="utf-8"))
    raw = payload.get("visual_acts") if isinstance(payload, dict) else None
    if not isinstance(raw, dict):
        raise ValueError(f"Crosswalk has no visual_acts: {crosswalk_path}")
    acts: dict[str, list[str]] = {}
    for act_id, spec in raw.items():
        tags = spec.get("micro_tags") if isinstance(spec, dict) else None
        if isinstance(tags, list):
            acts[str(act_id)] = [str(tag) for tag in tags if str(tag).strip()]
    return acts


def _tokens(line: str) -> list[str]:
    return [part.strip() for part in line.split(",") if part.strip()]


def match_fine_act(tokens: list[str], visual_acts: dict[str, list[str]]) -> str | None:
    """One fine act wins only when it is the sole act whose tags are all present."""
    present = {token.casefold() for token in tokens}
    winners: list[str] = []
    for act_id, tags in visual_acts.items():
        if not tags:
            continue
        if all(tag.casefold() in present for tag in tags):
            winners.append(act_id)
    if len(winners) == 1:
        return winners[0]
    return None


def framing_from_tokens(tokens: list[str]) -> str:
    folded = [token.casefold() for token in tokens]
    for word in SHOT_WORDS:
        if word in folded:
            return word
    for word in VIEW_WORDS:
        if word in folded:
            return word
    return "frame"


def _lane_txts(profile_dir: Path, stem: str) -> list[Path]:
    root = safe_output_path(profile_dir, LANE_REVIEW.as_posix())
    if not root.is_dir():
        return []
    return sorted(
        safe_output_path(root, path.relative_to(root).as_posix())
        for path in root.rglob("*.txt")
        if path.stem == stem and path.is_file()
    )


def _plate_json_path(image_path: Path) -> Path:
    return image_path.with_name(f"{image_path.stem}.plate.json")


def build_mine_plan(
    profile_slug: str,
    *,
    atlas_root: Path,
    visual_acts: dict[str, list[str]],
) -> list[MineItem]:
    profile_dir = safe_child(atlas_root, profile_slug)
    stage_root = safe_output_path(profile_dir, STAGE_REL.as_posix())
    if not stage_root.is_dir():
        return []
    planned: list[MineItem] = []
    images = sorted(
        path
        for path in stage_root.rglob("*")
        if path.is_file() and path.suffix.lower() in IMAGE_EXTS
    )
    for image_path in images:
        rel = image_path.relative_to(profile_dir).as_posix()
        safe_output_path(profile_dir, rel)
        txts = _lane_txts(profile_dir, image_path.stem)
        if not txts:
            planned.append(MineItem(rel_path=rel, status="waiting", reason="no comma line"))
            continue
        mined: list[tuple[str, str, str, Path]] = []
        for txt in txts:
            tokens = _tokens(txt.read_text(encoding="utf-8", errors="replace"))
            fine = match_fine_act(tokens, visual_acts)
            if fine is None:
                mined.append(("", "", "", txt))
                continue
            act_group = normalize_act_bucket(fine) or ""
            if act_group not in CANONICAL_ACTS:
                mined.append(("", "", "", txt))
                continue
            mined.append((fine, act_group, framing_from_tokens(tokens), txt))
        winners = [row for row in mined if row[0]]
        fine_ids = {row[0] for row in winners}
        if len(fine_ids) != 1:
            planned.append(
                MineItem(
                    rel_path=rel,
                    status="waiting",
                    reason="comma line did not name one fine act",
                )
            )
            continue
        fine, act_group, framing, txt = winners[0]
        planned.append(
            MineItem(
                rel_path=rel,
                status="pending",
                fine_act=fine,
                act_group=act_group,
                framing=framing,
                source_evidence=txt.relative_to(profile_dir).as_posix(),
            )
        )
    return planned


def _record(item: MineItem) -> dict[str, str]:
    return {
        "act_group": item.act_group,
        "fine_act": item.fine_act,
        "framing": item.framing,
        "krea_sentence": "",
        "written_by": WRITTEN_BY,
        "source_evidence": item.source_evidence,
        "confidence_tier": "draft_llm",
    }


def mine_profile(
    profile_slug: str,
    *,
    atlas_root: Path | None = None,
    crosswalk_path: Path | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    slug = str(profile_slug or "").strip()
    if not slug:
        raise ValueError("profile slug is required")
    eff_atlas = atlas_root if atlas_root is not None else _resolve_atlas_root()
    if eff_atlas is None or not eff_atlas.is_dir():
        raise FileNotFoundError("Atlas profiles root not found")
    profile_dir = safe_child(eff_atlas, slug)
    if not profile_dir.is_dir():
        raise FileNotFoundError(f"Profile not found: {profile_dir}")
    crosswalk = crosswalk_path if crosswalk_path is not None else default_crosswalk_path()
    if not crosswalk.is_file():
        raise FileNotFoundError(f"Crosswalk not found: {crosswalk}")
    plan = build_mine_plan(slug, atlas_root=eff_atlas, visual_acts=load_visual_acts(crosswalk))
    written = 0
    if apply:
        for item in plan:
            if item.status != "pending":
                continue
            record = _plate_json_path(Path(item.rel_path))
            _atomic_write_json(safe_output_path(profile_dir, record.as_posix()), _record(item))
            written += 1
    return {
        "mode": "apply" if apply else "dry_run",
        "profile": slug,
        "pending": sum(1 for item in plan if item.status == "pending"),
        "waiting": sum(1 for item in plan if item.status == "waiting"),
        "written": written,
        "items": [item.__dict__ for item in plan],
    }


def cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ref-studio mine-profile",
        description="Mine lane_review comma lines into plate.json beside 10_dup_clean stills.",
    )
    parser.add_argument("profile", help="Atlas profile slug (folder name).")
    parser.add_argument("--atlas-root", type=Path, default=None)
    parser.add_argument("--crosswalk", type=Path, default=None)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write plate.json. Does not move photos.",
    )
    args = parser.parse_args(argv)
    try:
        summary = mine_profile(
            args.profile,
            atlas_root=args.atlas_root,
            crosswalk_path=args.crosswalk,
            apply=bool(args.apply),
        )
    except (FileNotFoundError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps({key: value for key, value in summary.items() if key != "items"}, indent=2))
    return 0
