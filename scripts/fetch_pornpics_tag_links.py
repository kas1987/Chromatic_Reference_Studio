"""Fetch all tag URLs from https://www.pornpics.com/tags/ and store under data/pornpics/."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

DEFAULT_OUT = Path(__file__).resolve().parent.parent / "data" / "pornpics"
BASE = "https://www.pornpics.com"
TAGS_INDEX = f"{BASE}/tags/"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def fetch(url: str) -> str:
    response = requests.get(
        url,
        headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml"},
        timeout=60,
    )
    response.raise_for_status()
    return response.text


def normalize(href: str) -> str | None:
    if not href or href.startswith("#") or href.startswith("javascript:"):
        return None
    absolute = urljoin(BASE, href)
    parsed = urlparse(absolute)
    if parsed.netloc and "pornpics.com" not in parsed.netloc:
        return None
    path = parsed.path.rstrip("/") or "/"
    if not path.startswith("/tags/"):
        return None
    if path == "/tags":
        return TAGS_INDEX
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def extract_links(html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    found: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        link = normalize(anchor["href"])
        if link:
            found.add(link)
    return sorted(found)


def write_outputs(out_dir: Path, links: list[str], source_url: str, written_by: str) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "written_by": written_by,
        "source_evidence": source_url,
        "confidence_tier": "verified_cpu",
        "supersedes_id": None,
        "source_url": source_url,
        "fetched_at_utc": (
            datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        ),
        "count": len(links),
        "links": links,
    }
    json_path = out_dir / "tags_index_links.json"
    txt_path = out_dir / "tags_index_links.txt"
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    txt_path.write_text("\n".join(links) + ("\n" if links else ""), encoding="utf-8")
    print(f"{len(links)} links -> {json_path}")
    print(f"txt -> {txt_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Harvest pornpics.com /tags/ index links")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--url", default=TAGS_INDEX)
    parser.add_argument("--written-by", default="fetch_pornpics_tag_links.py")
    args = parser.parse_args()
    html = fetch(args.url)
    links = extract_links(html)
    write_outputs(args.out_dir, links, args.url, args.written_by)


if __name__ == "__main__":
    main()