"""Plain browser-UA HTTP for PornPics metadata. No cloudscraper or HTML caches."""

from __future__ import annotations

import random
from typing import Any

import requests

from .gallery import html_is_antibot_challenge

HTML_DELAY_RANGE = (10.0, 12.0)
CDN_DELAY_RANGE = (0.4, 0.75)
REQUEST_TIMEOUT = 20
BLOCK_HTTP_STATUSES = frozenset({403, 429, 503})

USER_AGENTS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0",
)


class AntiBotBlockedError(RuntimeError):
    """Raised on 403/429/503 or a CAPTCHA / challenge page."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.status = status_code


def polite_session() -> requests.Session:
    """Return a plain ``requests`` session with a browser User-Agent."""
    sess = requests.Session()
    sess.headers.update(
        {
            "User-Agent": random.choice(USER_AGENTS),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate",
            "DNT": "1",
            "Connection": "keep-alive",
            "Referer": "https://www.pornpics.com/",
        }
    )
    return sess


def html_delay_seconds() -> float:
    return random.uniform(*HTML_DELAY_RANGE)


def cdn_delay_seconds() -> float:
    return random.uniform(*CDN_DELAY_RANGE)


def fetch_html(session: Any, url: str, *, timeout: int = REQUEST_TIMEOUT) -> str:
    """GET HTML and fail closed on anti-bot. Does not persist the body."""
    resp = session.get(url, timeout=timeout)
    if resp.status_code in BLOCK_HTTP_STATUSES:
        raise AntiBotBlockedError(
            f"HTTP {resp.status_code} fetching {url}",
            status_code=int(resp.status_code),
        )
    resp.raise_for_status()
    text = resp.text or ""
    if html_is_antibot_challenge(text):
        raise AntiBotBlockedError(f"Anti-bot challenge encountered on {url}")
    return text
