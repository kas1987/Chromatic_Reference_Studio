from __future__ import annotations

from dataclasses import dataclass

from ..acts import CANONICAL_ACTS, normalize_act_bucket
from .parse import ParsedTag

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
    token_list = list(tokens)
    raw = slug.replace("-", "_")
    act = normalize_act_bucket(raw, token_list, caption=joined, atlas_folder="")
    if act is None:
        act = normalize_act_bucket(None, token_list, caption=joined, atlas_folder="")
    if act is None or act not in CANONICAL_ACTS:
        return None
    hint = next(
        (
            t
            for t in token_list
            if normalize_act_bucket(t.replace("-", "_"), caption=joined, atlas_folder="")
        ),
        raw or None,
    )
    confidence = (
        "high"
        if act in {"oral", "fluid_result", "multi_insertion", "one_site_penetration"}
        else "medium"
    )
    return (act, hint, confidence)