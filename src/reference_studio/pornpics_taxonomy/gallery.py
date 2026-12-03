"""Parse External Album Context from PornPics gallery HTML."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import unescape

# Accept both slug-suffixed and bare numeric gallery URLs:
#   /galleries/title-slug-90778867/  and  /galleries/90778867/
_GALLERY_ID_RE = re.compile(
    r"(?:/galleries/(?:[^/?#]*?-)?(\d{6,12})/?|(?:^|[^\d])(\d{6,12})/?(?:$|[?#]))"
)
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.I | re.S)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")

# gallery-dl / live pages use a non-breaking space after "Channel:"
_CHANNEL_BLOCK_RE = re.compile(
    r">Channel:\s*(?:&nbsp;|\u00a0|&nbsp)?\s*(.*?)</div>",
    re.I | re.S,
)
_MODELS_BLOCK_RE = re.compile(
    r">Models:\s*(.*?)(?:Categories:|Tags\s*List:|Views:|</div>\s*<div class=['\"]gallery-info)",
    re.I | re.S,
)
_CATEGORIES_BLOCK_RE = re.compile(
    r">Categories:\s*(.*?)(?:Tags\s*List:|Views:|</div>\s*<div class=['\"]gallery-info)",
    re.I | re.S,
)
_TAGS_BLOCK_RE = re.compile(
    r">Tags\s*List:\s*(.*?)(?:Views:|</div>\s*<div class=['\"]gallery-info|</div>\s*</div>)",
    re.I | re.S,
)
_ANCHOR_RE = re.compile(
    r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
    re.I | re.S,
)
_CHANNEL_HREF_RE = re.compile(r"/channels/([^/?#]+)/?", re.I)
_PORNSTAR_HREF_RE = re.compile(r"/pornstars/([^/?#]+)/?", re.I)
_TAG_HREF_RE = re.compile(r"/tags/([^/?#]+)/?", re.I)
_CATEGORY_HREF_RE = re.compile(
    r"^/(?!tags/|channels/|pornstars/|galleries/|search/|popular|recent|rating|likes|views|comments)([a-z0-9][a-z0-9\-]*)/?$",
    re.I,
)


@dataclass(frozen=True, slots=True)
class ParsedPerformer:
    display_name: str
    pornpics_slug: str
    profile_url: str


@dataclass(frozen=True, slots=True)
class ParsedGallery:
    gallery_id: str
    external_url: str
    external_title: str
    channel: str
    channels: list[str] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    performers: list[ParsedPerformer] = field(default_factory=list)


def extract_gallery_id(url: str) -> str:
    match = _GALLERY_ID_RE.search(url.strip())
    if not match:
        raise ValueError(f"Could not extract numeric gallery_id from URL: {url!r}")
    return match.group(1) or match.group(2)


def _clean_text(raw: str) -> str:
    text = unescape(_TAG_STRIP_RE.sub(" ", raw or ""))
    text = _WS_RE.sub(" ", text).strip()
    text = re.sub(r"\s*[-|]\s*PornPics.*$", "", text, flags=re.I).strip()
    return text


def extract_title(html: str, fallback: str = "") -> str:
    for regex in (_H1_RE, _TITLE_RE):
        match = regex.search(html)
        if match:
            text = _clean_text(match.group(1))
            if text:
                return text
    return fallback


def _unique(items: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        key = item.strip()
        if not key:
            continue
        low = key.lower()
        if low in seen:
            continue
        seen.add(low)
        out.append(key)
    return out


def _slugify_label(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", label.strip().lower())
    return slug.strip("-")


def _iter_anchors(block: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for match in _ANCHOR_RE.finditer(block or ""):
        href = unescape(match.group(1).strip())
        label = _clean_text(match.group(2))
        out.append((href, label))
    return out


def _normalize_path(href: str) -> str:
    href = href.strip()
    if href.startswith("https://www.pornpics.com"):
        href = href[len("https://www.pornpics.com") :]
    elif href.startswith("http://www.pornpics.com"):
        href = href[len("http://www.pornpics.com") :]
    elif href.startswith("https://pornpics.com"):
        href = href[len("https://pornpics.com") :]
    if not href.startswith("/"):
        href = "/" + href
    return href.split("?", 1)[0].split("#", 1)[0]


def parse_gallery_html(html: str, *, gallery_url: str) -> ParsedGallery:
    """Extract external title / channel / categories / tags / performers from gallery HTML."""
    gallery_id = extract_gallery_id(gallery_url)
    title = extract_title(html, fallback=f"pornpics_{gallery_id}")

    channels: list[str] = []
    channel_block = _CHANNEL_BLOCK_RE.search(html)
    if channel_block:
        for href, label in _iter_anchors(channel_block.group(1)):
            path = _normalize_path(href)
            if _CHANNEL_HREF_RE.search(path) or label:
                channels.append(label or _slugify_label(path.rsplit("/", 2)[-2]))
    channels = _unique(channels)

    performers: list[ParsedPerformer] = []
    models_block = _MODELS_BLOCK_RE.search(html)
    if models_block:
        for href, label in _iter_anchors(models_block.group(1)):
            path = _normalize_path(href)
            match = _PORNSTAR_HREF_RE.search(path)
            slug = match.group(1).lower() if match else _slugify_label(label)
            if not slug:
                continue
            performers.append(
                ParsedPerformer(
                    display_name=label or slug.replace("-", " ").title(),
                    pornpics_slug=slug,
                    profile_url=f"https://www.pornpics.com/pornstars/{slug}/",
                )
            )

    categories: list[str] = []
    cat_block = _CATEGORIES_BLOCK_RE.search(html)
    if cat_block:
        for href, label in _iter_anchors(cat_block.group(1)):
            path = _normalize_path(href)
            tag_match = _TAG_HREF_RE.search(path)
            cat_match = _CATEGORY_HREF_RE.search(path)
            if tag_match:
                categories.append(tag_match.group(1).lower())
            elif cat_match:
                categories.append(cat_match.group(1).lower())
            elif label:
                categories.append(_slugify_label(label))
    categories = _unique([c.lower() for c in categories])

    tags: list[str] = []
    tags_block = _TAGS_BLOCK_RE.search(html)
    if tags_block:
        for href, label in _iter_anchors(tags_block.group(1)):
            path = _normalize_path(href)
            tag_match = _TAG_HREF_RE.search(path)
            if tag_match:
                tags.append(tag_match.group(1).lower())
            elif label:
                tags.append(_slugify_label(label))
    tags = _unique([t.lower() for t in tags])

    return ParsedGallery(
        gallery_id=gallery_id,
        external_url=gallery_url.strip(),
        external_title=title,
        channel=channels[0] if channels else "",
        channels=channels,
        categories=categories,
        tags=tags,
        performers=performers,
    )


def pornstar_slug_to_atlas_slug(pornpics_slug: str) -> str:
    """Map `rachel-starr` → `rachel_starr` for exact Atlas directory match (no fuzzy names)."""
    return pornpics_slug.strip().lower().replace("-", "_")


def external_tags_for_provenance(parsed: ParsedGallery) -> list[str]:
    """Stable tag list for `shoots.external_tags_json` / scrape_meta (underscore form)."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in [*parsed.categories, *parsed.tags]:
        token = raw.strip().lower().replace("-", "_")
        if not token or token in seen:
            continue
        seen.add(token)
        out.append(token)
    return out
