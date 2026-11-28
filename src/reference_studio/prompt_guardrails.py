"""Shared prompt guardrail checks for Reference Library validation."""

from __future__ import annotations

import re

RETIRED_CHECKPOINT_RE = re.compile(
    r"(?:ponyrealism|cyberrealistic(?:xl)?|bsy[ _-]?(?:xl|pony))",
    re.IGNORECASE,
)

GENITAL_CONTEXT_RE = re.compile(
    r"\b(?:clit(?:oris|oral)?|vulva|labia|vagina(?:l)?|genital(?:s)?|"
    r"piercing|vch|pussy|penis|cock|anus|asshole)\b",
    re.IGNORECASE,
)

HOOD_TOKEN_RE = re.compile(r"\bhood(?:ed)?\b", re.IGNORECASE)

CLOTHING_HOOD_RE = re.compile(
    r"\b(?:hoodie|hooded\s+jacket|coat\s+hood)\b",
    re.IGNORECASE,
)


def find_retired_checkpoint(text: str) -> str | None:
    """Return the matched retired SDXL/Pony/CRP checkpoint token, or None."""
    if not text:
        return None
    match = RETIRED_CHECKPOINT_RE.search(text)
    return match.group(0) if match else None


def has_unguarded_hood_near_genital(text: str) -> bool:
    """Return True when 'hood' appears with genital/piercing context outside clothing."""
    if not text:
        return False
    cleaned = CLOTHING_HOOD_RE.sub("", text)
    return bool(HOOD_TOKEN_RE.search(cleaned) and GENITAL_CONTEXT_RE.search(cleaned))
