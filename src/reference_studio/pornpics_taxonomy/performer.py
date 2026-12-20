"""Parse PornPics performer-page metadata as read-only source observations."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import unescape

from .gallery import _clean_text, html_is_antibot_challenge

_ITEM_RE = re.compile(
    r'<div class=["\']item(?:\s[^"\']*)?["\']>\s*'
    r'<div class=["\']label["\']>(.*?)</div>\s*'
    r'(?:<div class=["\']item__content["\']>\s*)?'
    r'<div class=["\']value["\']>(.*?)</div>',
    re.I | re.S,
)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_ANCHOR_RE = re.compile(
    r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
    re.I | re.S,
)


@dataclass(frozen=True, slots=True)
class PerformerObservation:
    label: str
    value: str
    values: list[str] = field(default_factory=list)
    hrefs: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ParsedPerformerPage:
    profile_url: str
    observations: list[PerformerObservation]
    categories: list[str] = field(default_factory=list)


def _plain(raw: str) -> str:
    text = unescape(_TAG_STRIP_RE.sub(" ", raw or ""))
    return _WS_RE.sub(" ", text).strip()


def parse_performer_html(html: str, *, profile_url: str) -> ParsedPerformerPage:
    """Extract label/value rows, including Categories, from a performer page."""
    markup = html or ""
    if html_is_antibot_challenge(markup):
        raise ValueError(f"performer markup not recognized for {profile_url}")
    observations: list[PerformerObservation] = []
    categories: list[str] = []
    for match in _ITEM_RE.finditer(html or ""):
        label = _plain(match.group(1)).rstrip(":")
        value_html = match.group(2)
        value = _plain(value_html)
        hrefs: list[str] = []
        labels: list[str] = []
        for href, anchor_label in (
            (unescape(m.group(1).strip()), _clean_text(m.group(2)))
            for m in _ANCHOR_RE.finditer(value_html)
        ):
            hrefs.append(href)
            if anchor_label:
                labels.append(anchor_label)
        if not label and not value:
            continue
        observations.append(
            PerformerObservation(
                label=label,
                value=value,
                values=labels or ([value] if value else []),
                hrefs=hrefs,
            )
        )
        if label.casefold() == "categories":
            categories.extend(labels or [part.strip() for part in value.split(",") if part.strip()])
    if not observations:
        raise ValueError(f"performer markup not recognized for {profile_url}")
    # Live pages repeat the same item list; keep the first row per label.
    seen_labels: set[str] = set()
    uniq_obs: list[PerformerObservation] = []
    for row in observations:
        key = row.label.casefold()
        if not key or key in seen_labels:
            continue
        seen_labels.add(key)
        uniq_obs.append(row)
    seen: set[str] = set()
    uniq: list[str] = []
    for item in categories:
        key = item.strip()
        low = key.casefold()
        if not key or low in seen:
            continue
        seen.add(low)
        uniq.append(key)
    return ParsedPerformerPage(
        profile_url=profile_url.strip(),
        observations=uniq_obs,
        categories=uniq,
    )
