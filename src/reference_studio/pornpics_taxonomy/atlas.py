from __future__ import annotations

from pathlib import Path

DEFAULT_ATLAS_ROOT = Path(r"D:\.101_Persona_Metadata_Atlas\.01_Active_Atlas_Profiles")


def display_name_to_atlas_slug(display_name: str) -> str:
    return "_".join(part for part in display_name.lower().replace("-", " ").split() if part)


def resolve_atlas_profile(
    display_name: str,
    *,
    atlas_root: Path = DEFAULT_ATLAS_ROOT,
) -> tuple[str | None, str, bool]:
    slug = display_name_to_atlas_slug(display_name)
    if not atlas_root.is_dir():
        return None, "abstained", False
    if (atlas_root / slug).is_dir():
        return slug, "high", True
    return None, "abstained", False


def enrich_performers_with_atlas(
    performers: list[dict],
    *,
    atlas_root: Path = DEFAULT_ATLAS_ROOT,
) -> list[dict]:
    out: list[dict] = []
    for row in performers:
        merged = dict(row)
        if merged.get("atlas_profile"):
            merged.setdefault("atlas_confidence", "locked_human")
            merged.setdefault("atlas_reliable", True)
            out.append(merged)
            continue
        slug, confidence, reliable = resolve_atlas_profile(
            str(merged["display_name"]),
            atlas_root=atlas_root,
        )
        merged["atlas_profile"] = slug
        merged["atlas_confidence"] = confidence
        merged["atlas_reliable"] = reliable
        out.append(merged)
    return out