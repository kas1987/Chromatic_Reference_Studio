"""Canonical Act vocabulary and shared contract loader (ADR-0002)."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from pathlib import Path

CANONICAL_ACTS: tuple[str, ...] = (
    "body_only",
    "solo",
    "oral",
    "hands_and_feet",
    "one_site_penetration",
    "multi_insertion",
    "fluid_result",
)

EXCLUDED_NON_CANVAS_TERMS: frozenset[str] = frozenset(
    {
        "top",
        "bottom",
        "shaved",
        "clip",
        "dvd_only",
        "vr",
        "non_sexual",
        "pee",
        "gs",
        "onlyfans",
        "goon",
        "blonde_natural",
        "step_scenario",
        "k3nk_in",
        "k3nk_framepack",
        "k3nk_vid",
    }
)

_GROUP_ALIASES: dict[str, str] = {
    "body_only": "body_only",
    "body only": "body_only",
    "solo": "solo",
    "oral": "oral",
    "hands_and_feet": "hands_and_feet",
    "hands and feet": "hands_and_feet",
    "one_site_penetration": "one_site_penetration",
    "one-site penetration": "one_site_penetration",
    "one site penetration": "one_site_penetration",
    "multi_insertion": "multi_insertion",
    "multi insertion": "multi_insertion",
    "fluid_result": "fluid_result",
    "fluid result": "fluid_result",
}

_TERM_TO_GROUP: dict[str, str] = {
    "clothed": "body_only",
    "nude_posed": "body_only",
    "solo_masturbation": "solo",
    "masturbation": "solo",
    "oral_penetration_penis": "oral",
    "cunnilingus": "oral",
    "ass_to_mouth_contact": "oral",
    "blowjob": "oral",
    "hand_stimulation": "hands_and_feet",
    "foot_stimulation": "hands_and_feet",
    "handjob": "hands_and_feet",
    "footjob": "hands_and_feet",
    "anal_penetration": "one_site_penetration",
    "anal_toy_penetration": "one_site_penetration",
    "fisting": "one_site_penetration",
    "vaginal_penetration": "one_site_penetration",
    "vaginal_toy_penetration": "one_site_penetration",
    "vaginal_sex": "one_site_penetration",
    "doggy_style": "one_site_penetration",
    "missionary": "one_site_penetration",
    "cowgirl_riding": "one_site_penetration",
    "reverse_cowgirl": "one_site_penetration",
    "piledriver": "one_site_penetration",
    "double_anal_penetration": "multi_insertion",
    "double_penetration_mixed": "multi_insertion",
    "double_vaginal_penetration": "multi_insertion",
    "triple_anal_penetration": "multi_insertion",
    "triple_penetration": "multi_insertion",
    "triple_vaginal_penetration": "multi_insertion",
    "double_penetration": "multi_insertion",
    "double_anal": "multi_insertion",
    "ejaculation_on_face": "fluid_result",
    "visible_internal_ejaculation": "fluid_result",
    "oral_ingestion_semen": "fluid_result",
    "semen_exchange_oral": "fluid_result",
    "squirting": "fluid_result",
    "facial_cumshot": "fluid_result",
    "facial_incoming": "fluid_result",
    "blowbang": "fluid_result",
}

_HANDS_FEET_RE = re.compile(
    r"\b(?:handjob|hand[ _-]stimulation|footjob|foot[ _-]stimulation)\b",
    re.I,
)
_ORAL_RE = re.compile(
    r"\b(?:blowjob|oral[ _-]penetration[ _-]penis|cunnilingus|"
    r"ass[ _-]to[ _-]mouth[ _-]contact|fellatio|deepthroat)\b",
    re.I,
)
_MULTI_RE = re.compile(
    r"\b(?:double[ _-]penetration|double[ _-]anal|double[ _-]vaginal|"
    r"triple[ _-]penetration|triple[ _-]anal|triple[ _-]vaginal)\b",
    re.I,
)
_SOLO_RE = re.compile(r"\b(?:solo[ _-]masturbation|masturbation)\b", re.I)
_CREAMPIE_RE = re.compile(
    r"\b(?:creampie|visible[ _-]internal[ _-]ejaculation)\b", re.I
)


def load_canonical_acts_contract(
    ref_lib_root: Path | str | None = None,
) -> tuple[str, ...]:
    """Load `canonical_acts.json` at `REFERENCE_LIBRARY_ROOT`, falling back to `CANONICAL_ACTS`."""
    if ref_lib_root is not None:
        root = Path(ref_lib_root)
    else:
        env_root = os.environ.get("REFERENCE_LIBRARY_ROOT", "").strip()
        if env_root:
            root = Path(env_root)
        else:
            anchor = Path(__file__).resolve().anchor or "D:\\"
            root = Path(anchor) / ".116_Ref_Media"

    contract_path = root / "canonical_acts.json"
    if not contract_path.is_file():
        return CANONICAL_ACTS

    payload = json.loads(contract_path.read_text(encoding="utf-8"))
    raw = payload.get("canonical_acts") if isinstance(payload, dict) else None
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"Invalid canonical_acts contract in {contract_path}")
    return tuple(str(item).strip() for item in raw if str(item).strip())


def normalize_act_bucket(
    raw: str | None,
    tags: Sequence[str] = (),
    *,
    caption: str = "",
    atlas_folder: str = "",
) -> str | None:
    """Normalize an allowed visual ID, scene act_type, or Atlas folder into one of the 7 acts."""
    folder_clean = str(atlas_folder or "").strip().lower()
    cap_and_tags = " ".join([str(caption or ""), *(str(t) for t in tags if t)]).strip()

    if folder_clean:
        if folder_clean in ("face", "ptosis"):
            return "body_only"
        if folder_clean == "other":
            if _SOLO_RE.search(cap_and_tags):
                return "solo"
            return "body_only"
        if folder_clean == "cumshot":
            return "fluid_result"
        if folder_clean == "blowjob":
            if _HANDS_FEET_RE.search(cap_and_tags) and not _ORAL_RE.search(
                cap_and_tags
            ):
                return "hands_and_feet"
            return "oral"
        if folder_clean == "vaginal":
            if _CREAMPIE_RE.search(cap_and_tags):
                return "fluid_result"
            return "one_site_penetration"
        if folder_clean == "sex":
            if _MULTI_RE.search(cap_and_tags):
                return "multi_insertion"
            if re.search(r"\bcunnilingus\b", cap_and_tags, re.I):
                return "oral"
            if _SOLO_RE.search(cap_and_tags):
                return "solo"
            return "one_site_penetration"

    tokens: list[str] = []
    if raw:
        tokens.append(str(raw))
    tokens.extend(str(t) for t in tags if t)

    for cand in tokens:
        norm = cand.strip().lower()
        if not norm:
            continue
        if norm in _GROUP_ALIASES:
            return _GROUP_ALIASES[norm]
        snake = re.sub(r"[-\s]+", "_", norm)
        if snake in EXCLUDED_NON_CANVAS_TERMS:
            continue
        if snake in _TERM_TO_GROUP:
            return _TERM_TO_GROUP[snake]

    return None
