from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


@dataclass(frozen=True, slots=True)
class IndexSnapshot:
    source_path: str
    source_url: str
    fetched_at_utc: str
    written_by: str
    links: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ParsedTag:
    slug: str
    url: str
    label: str
    tokens: tuple[str, ...]


_SLUG_RE = re.compile(r"^/tags/([^/]+)/?$")


def slug_from_url(url: str) -> str:
    path = urlparse(url).path
    match = _SLUG_RE.match(path)
    if not match:
        raise ValueError(f"Not a pornpics tag URL: {url!r}")
    return match.group(1).lower()


def label_from_slug(slug: str) -> str:
    return " ".join(part.capitalize() for part in slug.split("-") if part)


def load_index(index_json: Path) -> IndexSnapshot:
    raw = json.loads(index_json.read_text(encoding="utf-8"))
    links = raw.get("links")
    if not isinstance(links, list):
        raise ValueError("index JSON must contain a links array")
    cleaned = tuple(sorted({str(item).strip() for item in links if str(item).strip()}))
    return IndexSnapshot(
        source_path=str(index_json.resolve()),
        source_url=str(raw.get("source_url") or "https://www.pornpics.com/tags/"),
        fetched_at_utc=str(raw.get("fetched_at_utc") or ""),
        written_by=str(raw.get("written_by") or ""),
        links=cleaned,
    )


def parse_tags(snapshot: IndexSnapshot) -> list[ParsedTag]:
    out: list[ParsedTag] = []
    for url in snapshot.links:
        slug = slug_from_url(url)
        tokens = tuple(t for t in slug.split("-") if t)
        canonical_url = f"https://www.pornpics.com/tags/{slug}/"
        out.append(
            ParsedTag(
                slug=slug,
                url=canonical_url,
                label=label_from_slug(slug),
                tokens=tokens,
            )
        )
    out.sort(key=lambda item: item.slug)
    return out