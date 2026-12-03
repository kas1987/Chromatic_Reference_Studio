"""Filesystem containment, path traversal protection, and loopback remote checks."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_RESERVED_WINDOWS_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_LOOPBACK_REMOTES = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost"})


class PathTraversalError(ValueError):
    """Raised when a requested relative path escapes or violates root containment."""


def rel_is_rooted(rel_path: str) -> bool:
    """Lexically verify that rel_path is a safe relative path before touching the filesystem."""
    if not isinstance(rel_path, str):
        return False
    stripped = rel_path.strip()
    if not stripped or "\x00" in rel_path:
        return False
    if stripped.startswith(("/", "\\")) or _DRIVE_PREFIX_RE.match(stripped):
        return False

    parts = [p for p in re.split(r"[\\/]+", stripped) if p]
    if not parts:
        return False
    for part in parts:
        if part in (".", ".."):
            return False
        stem = part.split(".", 1)[0].upper()
        if stem in _RESERVED_WINDOWS_NAMES:
            return False
    return True


def is_path_under(candidate: Path, root: Path) -> bool:
    """Return True if resolved candidate stays inside resolved root (handles cross-drive)."""
    try:
        cand_real = Path(os.path.realpath(candidate))
        root_real = Path(os.path.realpath(root))
        cand_real.relative_to(root_real)
        return True
    except (OSError, ValueError):
        return False


def validate_relative_path(raw: str, base_dir: Path) -> tuple[Path, str]:
    """Validate and resolve a relative path under base_dir, returning (resolved, rel_posix)."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Empty path")
    if "\x00" in raw:
        raise PathTraversalError("Null byte in path")

    stripped = raw.strip()
    if stripped.startswith(("/", "\\")) or _DRIVE_PREFIX_RE.match(stripped):
        raise PathTraversalError(f"Absolute path rejected: {raw!r}")

    raw_parts = [p for p in re.split(r"[\\/]+", stripped) if p]
    clean_parts: list[str] = []
    for part in raw_parts:
        if part == ".":
            continue
        if part == "..":
            raise PathTraversalError(f"Parent traversal rejected: {raw!r}")
        stem = part.split(".", 1)[0].upper()
        if stem in _RESERVED_WINDOWS_NAMES:
            raise PathTraversalError(f"Reserved device name rejected: {raw!r}")
        clean_parts.append(part)

    if not clean_parts:
        raise ValueError("Empty relative path")

    base_resolved = Path(os.path.realpath(base_dir))
    candidate = Path(os.path.realpath(base_resolved.joinpath(*clean_parts)))
    if not is_path_under(candidate, base_resolved):
        raise PathTraversalError(f"Resolved path escapes root: {raw!r}")

    rel_posix = candidate.relative_to(base_resolved).as_posix()
    return candidate, rel_posix


def safe_resolve_under(root: Path, rel_path: str) -> Path:
    """Resolve rel_path under root, rejecting traversal, UNC paths, and escapes."""
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise ValueError(f"Unsafe relative path: {rel_path!r}")
    if not rel_is_rooted(rel_path):
        raise PathTraversalError(f"Unsafe relative path: {rel_path!r}")
    resolved, _ = validate_relative_path(rel_path, root)
    return resolved


def is_loopback_remote(remote: str | None) -> bool:
    """Return True only when request.remote is a local loopback address."""
    if not remote:
        return False
    return remote.strip().lower() in _LOOPBACK_REMOTES


def ensure_json_dict(payload: Any) -> dict[str, Any]:
    """Coerce non-dict JSON payloads (lists, scalars, None) to an empty dict."""
    return payload if isinstance(payload, dict) else {}


def normalize_relative_posix(raw: str | None) -> str:
    """Lexically normalize a library-relative path to POSIX form without leading `./` or `/`."""
    if raw is None:
        return ""
    text = str(raw).strip()
    if not text:
        return ""
    if "\x00" in text:
        raise PathTraversalError("Null byte in path")
    if _DRIVE_PREFIX_RE.match(text):
        raise PathTraversalError(f"Absolute path rejected: {raw!r}")
    parts = [p for p in re.split(r"[\\/]+", text) if p and p != "."]
    if not parts:
        return ""
    for part in parts:
        if part == "..":
            raise PathTraversalError(f"Parent traversal rejected: {raw!r}")
        stem = part.split(".", 1)[0].upper()
        if stem in _RESERVED_WINDOWS_NAMES:
            raise PathTraversalError(f"Reserved device name rejected: {raw!r}")
    return "/".join(parts)

