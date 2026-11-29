from __future__ import annotations

import re
from dataclasses import dataclass

from .parse import ParsedTag

CANONICAL_ACTS: tuple[str, ...] = (
    "body_only",
    "solo",
    "oral",
    "hands_and_feet",
    "one_site_penetration",
    "multi_insertion",
    "fluid_result",
)

PRIMARY_CATEGORIES: tuple[str, ...] = (
    "act_candidate",
    "subject",
    "demographic",
    "format",
    "meta",
    "unknown",
)


@dataclass(frozen=True, slots=True)
class TagClassification:
    primary_category: str
    canonical_act_group: str | None
    visual_act_hint: str | None
    confidence: str
    reliable: bool
    source: str


def _contains_any(slug: str, tokens: set[str], needles: tuple[str, ...]) -> bool:
    if any(needle in slug for needle in needles):
        return True
    return any(token in needles for token in tokens)


def classify_tag(tag: ParsedTag) -> TagClassification:
    slug = tag.slug
    tokens = set(tag.tokens)
    joined = " ".join(tag.tokens)

    if slug.startswith("ai-") or tokens & {"ai", "cartoon", "anime", "hentai", "3d"}:
        return TagClassification("format", None, None, "high", True, "slug_rules_v1")

    demographic_markers = {
        "teen",
        "milf",
        "mature",
        "granny",
        "ebony",
        "latina",
        "asian",
        "african",
        "indian",
        "arab",
        "bbw",
        "petite",
        "amateur",
    }
    if tokens & demographic_markers and not _act_signal(slug, tokens):
        return TagClassification("demographic", None, None, "medium", True, "slug_rules_v1")

    if _contains_any(slug, tokens, ("selfie", "mirror", "instagram", "onlyfans")):
        return TagClassification("meta", None, None, "medium", True, "slug_rules_v1")

    act = _infer_act(slug, tokens, joined)
    if act is not None:
        group, hint, confidence = act
        return TagClassification(
            "act_candidate",
            group,
            hint,
            confidence,
            confidence in {"high", "medium"},
            "slug_rules_v1",
        )

    if _subject_only(slug, tokens):
        return TagClassification("subject", None, None, "medium", True, "slug_rules_v1")

    return TagClassification("unknown", None, None, "abstained", False, "slug_rules_v1")


def _act_signal(slug: str, tokens: set[str]) -> bool:
    return _infer_act(slug, tokens, " ".join(tokens)) is not None


def _subject_only(slug: str, tokens: set[str]) -> bool:
    subject_terms = {
        "ass",
        "tits",
        "boobs",
        "pussy",
        "nipples",
        "feet",
        "legs",
        "yoga",
        "pants",
        "bikini",
        "lingerie",
        "stockings",
        "heels",
        "thong",
        "nude",
        "naked",
    }
    return bool(tokens & subject_terms or any(term in slug for term in subject_terms))


def _infer_act(
    slug: str,
    tokens: set[str],
    joined: str,
) -> tuple[str, str | None, str] | None:
    if _contains_any(
        slug,
        tokens,
        (
            "creampie",
            "cumshot",
            "facial",
            "cum-on",
            "cum-in",
            "swallow",
            "gokkun",
            "bukkake",
            "cumflation",
        ),
    ):
        hint = "visible_internal_ejaculation" if "creampie" in slug else "ejaculation_on_face"
        if "swallow" in slug or "gokkun" in slug or "mouth" in slug:
            hint = "oral_ingestion_semen"
        return ("fluid_result", hint, "high")

    if _contains_any(
        slug,
        tokens,
        (
            "blowjob",
            "deepthroat",
            "cunnilingus",
            "facesitting",
            "face-sitting",
            "rimjob",
            "rimming",
            "69",
        ),
    ):
        is_penile = "blowjob" in joined or "deepthroat" in joined
        hint = "oral_penetration_penis" if is_penile else "cunnilingus"
        return ("oral", hint, "high")

    if _contains_any(slug, tokens, ("handjob", "footjob", "hand-job", "foot-job")):
        hint = "foot_stimulation" if "foot" in joined else "hand_stimulation"
        return ("hands_and_feet", hint, "high")

    if _contains_any(
        slug,
        tokens,
        (
            "masturbat",
            "dildo",
            "vibrator",
            "toy",
            "fingering",
            "squirt",
        ),
    ) and not _contains_any(slug, tokens, ("double", "threesome", "gangbang", "dp")):
        if "squirt" in slug:
            return ("fluid_result", "squirting", "medium")
        return ("solo", "solo_masturbation", "medium")

    if _contains_any(
        slug,
        tokens,
        (
            "threesome",
            "gangbang",
            "orgy",
            "double-penetration",
            "double-penetration",
            "dp",
            "dbl",
            "airtight",
            "mmf",
            "ffm",
            "foursome",
        ),
    ) or re.search(r"(^|-)dp($|-)", slug):
        return ("multi_insertion", "double_penetration", "high")

    if _contains_any(
        slug,
        tokens,
        (
            "anal",
            "doggy",
            "missionary",
            "cowgirl",
            "piledriver",
            "fisting",
            "vaginal",
            "sex",
            "penetration",
            "pov",
        ),
    ):
        hint = "anal_penetration" if "anal" in joined else "vaginal_penetration"
        if "fisting" in joined:
            hint = "fisting"
        return ("one_site_penetration", hint, "medium")

    if _contains_any(slug, tokens, ("clothed", "dressed", "sfw", "non-nude")):
        return ("body_only", "body_view", "low")

    return None