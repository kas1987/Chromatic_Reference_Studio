#!/usr/bin/env python3
"""Fail if any image, video, audio or model-weight file would reach the Git remote.

Policy: images and media are NEVER committed or pushed to GitHub. Media lives on local
disk (e.g. the studio reference library) and is excluded by .gitignore.

Modes (stdlib only, fast):
  --staged            files staged for commit (pre-commit hook)
  --tracked           every tracked file at HEAD (CI)
  --range A..B        every file added or modified by commits in A..B (pre-push, CI)
  --pre-push          read refs from stdin as git passes them to a pre-push hook

Detection is by extension AND by magic bytes, so a renamed .png is still caught.

written_by: cursor-agent | source_evidence: user policy 2026-11-29 |
confidence_tier: verified_cpu | supersedes: null
"""

from __future__ import annotations

import subprocess
import sys

BLOCKED_EXT = {
    # images
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".bmp",
    ".tif",
    ".tiff",
    ".avif",
    ".heic",
    ".heif",
    ".ico",
    ".psd",
    ".exr",
    ".hdr",
    ".svgz",
    # video / audio
    ".mp4",
    ".mov",
    ".webm",
    ".mkv",
    ".avi",
    ".wmv",
    ".m4v",
    ".flv",
    ".mp3",
    ".wav",
    ".flac",
    ".ogg",
    ".m4a",
    ".aac",
    # model weights / binaries that are effectively media
    ".safetensors",
    ".gguf",
    ".ckpt",
    ".pt",
    ".pth",
    ".onnx",
    ".bin",
}

# (offset, signature) pairs checked against the first bytes of each file.
MAGIC = [
    (0, b"\x89PNG\r\n\x1a\n"),
    (0, b"\xff\xd8\xff"),
    (0, b"GIF87a"),
    (0, b"GIF89a"),
    (0, b"BM"),
    (0, b"II*\x00"),
    (0, b"MM\x00*"),
    (4, b"ftyp"),
    (0, b"\x1aE\xdf\xa3"),  # matroska / webm
    (0, b"OggS"),
    (0, b"fLaC"),
    (0, b"ID3"),
    (0, b"GGUF"),
]

MAX_BYTES = 5 * 1024 * 1024  # any single non-text file above this is also refused


def _git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args])


def _ext(path: str) -> str:
    dot = path.rfind(".")
    slash = max(path.rfind("/"), path.rfind("\\"))
    return path[dot:].lower() if dot > slash else ""


def _sniff(data: bytes) -> bool:
    head = data[:16]
    if head[:2] == b"BM" and len(data) < 64:
        return False  # too short to be a real bitmap; avoid false positives on text
    for offset, sig in MAGIC:
        if head[offset : offset + len(sig)] == sig:
            if sig == b"BM":
                continue  # extension check covers .bmp; "BM" alone is too noisy
            return True
    if head[:4] == b"RIFF" and data[8:12] in (b"WEBP", b"WAVE", b"AVI "):
        return True
    return False


def _blob(spec: str) -> bytes | None:
    try:
        return _git("show", spec)
    except subprocess.CalledProcessError:
        return None


def _paths(raw: bytes) -> list[str]:
    return [p.decode("utf-8", "surrogateescape") for p in raw.split(b"\0") if p]


def check(paths_and_blobs: list[tuple[str, str]]) -> list[str]:
    """paths_and_blobs: (path, git object spec such as ':path' or 'HEAD:path')."""
    bad: list[str] = []
    for path, spec in paths_and_blobs:
        if _ext(path) in BLOCKED_EXT:
            bad.append(f"{path}  (blocked extension {_ext(path)})")
            continue
        data = _blob(spec)
        if data is None:
            continue
        if _sniff(data):
            bad.append(f"{path}  (media magic bytes)")
        elif len(data) > MAX_BYTES and b"\0" in data[:8192]:
            bad.append(f"{path}  (binary > {MAX_BYTES // (1024 * 1024)} MB)")
    return bad


def staged() -> list[tuple[str, str]]:
    out = _git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z")
    return [(p, f":{p}") for p in _paths(out)]


def tracked() -> list[tuple[str, str]]:
    return [(p, f"HEAD:{p}") for p in _paths(_git("ls-files", "-z"))]


def in_range(rng: str) -> list[tuple[str, str]]:
    _, _, head = rng.partition("..")
    head = head or "HEAD"
    revs = _git("rev-list", rng).decode().split()
    seen: dict[tuple[str, str], None] = {}
    for rev in revs:
        out = _git(
            "diff-tree", "--no-commit-id", "--name-only", "-r", "--diff-filter=AM", "-z", rev
        )
        for p in _paths(out):
            seen[(p, f"{rev}:{p}")] = None
    return list(seen)


def pre_push() -> list[tuple[str, str]]:
    zero = "0" * 40
    items: list[tuple[str, str]] = []
    for line in sys.stdin.read().splitlines():
        parts = line.split()
        if len(parts) != 4:
            continue
        _lref, lsha, _rref, rsha = parts
        if lsha == zero:
            continue  # deleting a ref
        if rsha == zero:
            # new branch: everything not already on any remote
            revs = _git("rev-list", lsha, "--not", "--remotes").decode().split()
            for rev in revs:
                out = _git(
                    "diff-tree",
                    "--no-commit-id",
                    "--name-only",
                    "-r",
                    "--diff-filter=AM",
                    "-z",
                    rev,
                )
                items.extend((p, f"{rev}:{p}") for p in _paths(out))
        else:
            items.extend(in_range(f"{rsha}..{lsha}"))
    return items


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    mode = argv[0]
    if mode == "--staged":
        items = staged()
    elif mode == "--tracked":
        items = tracked()
    elif mode == "--range" and len(argv) > 1:
        items = in_range(argv[1])
    elif mode == "--pre-push":
        items = pre_push()
    else:
        print(__doc__)
        return 2
    bad = check(items)
    if bad:
        print("[no-media] BLOCKED: images/media must never be committed or pushed to GitHub:")
        for b in bad:
            print(f"  - {b}")
        print("[no-media] Keep media on local disk and add its path to .gitignore.")
        return 1
    print(f"[no-media] OK ({len(items)} files checked, mode {mode})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
