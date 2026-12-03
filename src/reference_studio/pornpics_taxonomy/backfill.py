"""Resumable rate-limited backfill of External Album Context for pornpics_* shoots."""

from __future__ import annotations

import json
import random
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .album import upsert_external_album
from .atlas import DEFAULT_ATLAS_ROOT
from .gallery import (
    external_tags_for_provenance,
    parse_gallery_html,
)

DEFAULT_PORNPICS_DB = Path(r"D:\.115_Chromatic_Reference_Studio\data\pornpics\pornpics_tags.db")
DEFAULT_REF_LIB = Path(r"D:\.116_Ref_Media")
DEFAULT_STATE = Path(r"D:\.115_Chromatic_Reference_Studio\data\pornpics\album_backfill_state.json")
HTML_DELAY_RANGE = (10.0, 12.0)


@dataclass
class ShootTarget:
    shoot_key: str
    gallery_id: str
    external_url: str
    local_path: str = ""
    scrape_meta_path: Path | None = None


@dataclass
class BackfillSummary:
    total: int = 0
    done: int = 0
    skipped: int = 0
    failed: int = 0
    blocked: bool = False
    errors: list[str] = field(default_factory=list)


FetchFn = Callable[[str], str]
SleepFn = Callable[[float], None]


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _load_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"completed": {}, "failed": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"completed": {}, "failed": {}}
    if not isinstance(data, dict):
        return {"completed": {}, "failed": {}}
    data.setdefault("completed", {})
    data.setdefault("failed", {})
    return data


def _save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _find_scrape_meta(ref_lib: Path, shoot_key: str, local_path: str = "") -> Path | None:
    candidates = [ref_lib / "shoots" / shoot_key / "scrape_meta.json"]
    if local_path:
        candidates.append(ref_lib / local_path.replace("\\", "/") / "scrape_meta.json")
    # Collection subfolders: shoots/<lane>/pornpics_<id>/scrape_meta.json
    candidates.extend(ref_lib.glob(f"shoots/**/{shoot_key}/scrape_meta.json"))
    seen: set[Path] = set()
    for cand in candidates:
        resolved = cand.resolve() if cand.exists() else cand
        if resolved in seen:
            continue
        seen.add(resolved)
        if cand.is_file():
            return cand
    return None


def discover_pornpics_targets(
    *,
    ref_lib: Path = DEFAULT_REF_LIB,
    library_db: Path | None = None,
) -> list[ShootTarget]:
    """Discover all pornpics_* shoots from reference_library.db and/or scrape_meta files."""
    ref_lib = Path(ref_lib)
    db_path = Path(library_db) if library_db else ref_lib / "reference_library.db"
    by_key: dict[str, ShootTarget] = {}

    if db_path.is_file():
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        try:
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(shoots)").fetchall()}
            if "shoot_key" in cols:
                local_sel = "local_path" if "local_path" in cols else "'' AS local_path"
                url_sel = (
                    "external_url"
                    if "external_url" in cols
                    else "'' AS external_url"
                )
                rows = conn.execute(
                    f"""
                    SELECT shoot_key, {local_sel}, {url_sel}
                    FROM shoots
                    WHERE shoot_key LIKE 'pornpics_%'
                    ORDER BY shoot_key
                    """
                ).fetchall()
                for row in rows:
                    shoot_key = str(row["shoot_key"])
                    gid = shoot_key.removeprefix("pornpics_")
                    meta_path = _find_scrape_meta(
                        ref_lib, shoot_key, str(row["local_path"] or "")
                    )
                    url = str(row["external_url"] or "").strip()
                    if not url and meta_path and meta_path.is_file():
                        try:
                            meta = json.loads(meta_path.read_text(encoding="utf-8"))
                            url = str(meta.get("url") or meta.get("external_url") or "")
                        except (OSError, json.JSONDecodeError):
                            url = ""
                    if not url:
                        url = f"https://www.pornpics.com/galleries/{gid}/"
                    by_key[shoot_key] = ShootTarget(
                        shoot_key=shoot_key,
                        gallery_id=gid,
                        external_url=url,
                        local_path=str(row["local_path"] or ""),
                        scrape_meta_path=meta_path,
                    )
        finally:
            conn.close()

    # Also pick up on-disk scrape_meta not yet in DB
    for meta_path in ref_lib.glob("shoots/**/pornpics_*/scrape_meta.json"):
        shoot_key = meta_path.parent.name
        if not shoot_key.startswith("pornpics_") or shoot_key in by_key:
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        gid = str(meta.get("gallery_id") or shoot_key.removeprefix("pornpics_"))
        url = str(meta.get("url") or meta.get("external_url") or "").strip()
        if not url:
            url = f"https://www.pornpics.com/galleries/{gid}/"
        by_key[shoot_key] = ShootTarget(
            shoot_key=shoot_key,
            gallery_id=str(gid),
            external_url=url,
            local_path=str(meta_path.parent.relative_to(ref_lib)).replace("\\", "/"),
            scrape_meta_path=meta_path,
        )

    return [by_key[k] for k in sorted(by_key)]


def merge_scrape_meta(meta_path: Path | None, payload: dict[str, Any]) -> dict[str, Any]:
    """Merge album fields into scrape_meta.json without dropping prior keys."""
    existing: dict[str, Any] = {}
    if meta_path and meta_path.is_file():
        try:
            loaded = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError):
            existing = {}
    merged = dict(existing)
    merged.update(payload)
    if meta_path is not None:
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = meta_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(meta_path)
    return merged


def ensure_shoots_provenance_columns(conn: sqlite3.Connection) -> None:
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(shoots)").fetchall()}
    for name, decl in (
        ("source", "TEXT NOT NULL DEFAULT ''"),
        ("external_gallery_id", "TEXT NOT NULL DEFAULT ''"),
        ("external_url", "TEXT NOT NULL DEFAULT ''"),
        ("channel", "TEXT NOT NULL DEFAULT ''"),
        ("external_tags_json", "TEXT NOT NULL DEFAULT '[]'"),
    ):
        if name not in cols:
            conn.execute(f"ALTER TABLE shoots ADD COLUMN {name} {decl}")


def apply_shoot_provenance(
    *,
    library_db: Path,
    shoot_key: str,
    source: str,
    external_gallery_id: str,
    external_url: str,
    channel: str,
    external_tags: list[str],
) -> None:
    """Update shoots provenance only — never touches plate act columns."""
    conn = sqlite3.connect(str(library_db))
    try:
        has = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='shoots'"
        ).fetchone()
        if not has:
            return
        with conn:
            ensure_shoots_provenance_columns(conn)
            conn.execute(
                """
                UPDATE shoots
                SET source = ?,
                    external_gallery_id = ?,
                    external_url = ?,
                    channel = ?,
                    external_tags_json = ?
                WHERE shoot_key = ?
                """,
                (
                    source,
                    external_gallery_id,
                    external_url,
                    channel,
                    json.dumps(external_tags, ensure_ascii=False),
                    shoot_key,
                ),
            )
    finally:
        conn.close()


def snapshot_plate_acts(library_db: Path) -> dict[str, str]:
    """Map stable plate identity → act_group for Machine Act + Training Act rows.

    Prefer ``plate_file`` / ``sha256`` over mutable ``plate_id`` values so concurrent
    organize/id-normalization does not look like an act overwrite.
    """
    out: dict[str, str] = {}
    if not Path(library_db).is_file():
        return out
    conn = sqlite3.connect(str(library_db))
    try:
        tables = {
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "shoot_plates" in tables:
            sp_cols = {
                str(r[1]) for r in conn.execute("PRAGMA table_info(shoot_plates)")
            }
            if "plate_file" in sp_cols:
                key_expr = "plate_file"
            elif "sha256" in sp_cols:
                key_expr = "sha256"
            else:
                key_expr = "plate_id" if "plate_id" in sp_cols else "id"
            for row in conn.execute(
                f"SELECT {key_expr}, act_group FROM shoot_plates"
            ).fetchall():
                out[f"shoot_plates:{row[0]}"] = str(row[1] or "")
        if "plates" in tables:
            p_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(plates)")}
            key_expr = "plate_file" if "plate_file" in p_cols else "id"
            for row in conn.execute(f"SELECT {key_expr}, act_group FROM plates").fetchall():
                out[f"plates:{row[0]}"] = str(row[1] or "")
        if "plate_depth_tags" in tables:
            d_cols = {
                str(r[1]) for r in conn.execute("PRAGMA table_info(plate_depth_tags)")
            }
            if "plate_file" in d_cols:
                for row in conn.execute(
                    "SELECT plate_file, act_group FROM plate_depth_tags"
                ).fetchall():
                    out[f"plate_depth_tags:{row[0]}"] = str(row[1] or "")
            else:
                for row in conn.execute(
                    "SELECT plate_id, act_group FROM plate_depth_tags"
                ).fetchall():
                    out[f"plate_depth_tags:{row[0]}"] = str(row[1] or "")
    finally:
        conn.close()
    return out


def backfill_album_context(
    *,
    targets: list[ShootTarget],
    fetch_html: FetchFn,
    pornpics_db: Path = DEFAULT_PORNPICS_DB,
    library_db: Path | None = None,
    atlas_root: Path = DEFAULT_ATLAS_ROOT,
    state_path: Path = DEFAULT_STATE,
    sleep_fn: SleepFn = time.sleep,
    delay_range: tuple[float, float] = HTML_DELAY_RANGE,
    force: bool = False,
    update_library: bool = True,
    update_scrape_meta: bool = True,
    written_by: str = "backfill_pornpics_album_context",
) -> BackfillSummary:
    """Fetch gallery HTML for each target, upsert albums, update provenance. Resumable."""
    state = _load_state(state_path)
    summary = BackfillSummary(total=len(targets))
    completed: dict[str, Any] = dict(state.get("completed") or {})
    fetches = 0

    for target in targets:
        if not force and target.shoot_key in completed:
            summary.skipped += 1
            continue
        if fetches > 0:
            # Rate-limit between live HTML fetches only
            sleep_fn(random.uniform(*delay_range))

        try:
            html = fetch_html(target.external_url)
            lower = html.lower()
            if any(
                token in lower
                for token in (
                    "cf-turnstile",
                    "just a moment",
                    "verify you are human",
                    "attention required!",
                    "access denied",
                )
            ) and "gallery-info" not in lower:
                summary.blocked = True
                summary.failed += 1
                summary.errors.append(f"anti-bot on {target.shoot_key}")
                state["failed"][target.shoot_key] = {
                    "error": "anti-bot",
                    "at": _utc_now(),
                }
                _save_state(state_path, state)
                break

            parsed = parse_gallery_html(html, gallery_url=target.external_url)
            upsert_external_album(
                db_path=pornpics_db,
                parsed=parsed,
                shoot_key=target.shoot_key,
                atlas_root=atlas_root,
                written_by=written_by,
                source_evidence=target.external_url,
            )
            tags = external_tags_for_provenance(parsed)
            meta_payload = {
                "source": "pornpics",
                "gallery_id": int(parsed.gallery_id)
                if parsed.gallery_id.isdigit()
                else parsed.gallery_id,
                "shoot_key": target.shoot_key,
                "url": parsed.external_url,
                "title": parsed.external_title,
                "channel": parsed.channel,
                "channels": list(parsed.channels),
                "categories": list(parsed.categories),
                "tags": list(parsed.tags),
                "external_tags": tags,
                "performers": [
                    {
                        "display_name": p.display_name,
                        "pornpics_slug": p.pornpics_slug,
                        "profile_url": p.profile_url,
                    }
                    for p in parsed.performers
                ],
            }
            if update_scrape_meta:
                meta_path = target.scrape_meta_path
                if meta_path is None and library_db is not None:
                    # Prefer existing shoot folder under ref lib
                    ref_root = Path(library_db).parent
                    meta_path = _find_scrape_meta(
                        ref_root, target.shoot_key, target.local_path
                    )
                if meta_path is not None:
                    merge_scrape_meta(meta_path, meta_payload)

            if update_library and library_db is not None and Path(library_db).is_file():
                apply_shoot_provenance(
                    library_db=library_db,
                    shoot_key=target.shoot_key,
                    source="pornpics",
                    external_gallery_id=parsed.gallery_id,
                    external_url=parsed.external_url,
                    channel=parsed.channel,
                    external_tags=tags,
                )

            completed[target.shoot_key] = {
                "gallery_id": parsed.gallery_id,
                "channel": parsed.channel,
                "tag_count": len(tags),
                "performer_count": len(parsed.performers),
                "at": _utc_now(),
            }
            state["completed"] = completed
            state.get("failed", {}).pop(target.shoot_key, None)
            _save_state(state_path, state)
            summary.done += 1
            fetches += 1
        except Exception as exc:  # noqa: BLE001 - persist per-shoot failure; continue
            summary.failed += 1
            fetches += 1
            summary.errors.append(f"{target.shoot_key}: {exc}")
            state.setdefault("failed", {})[target.shoot_key] = {
                "error": str(exc),
                "at": _utc_now(),
            }
            _save_state(state_path, state)
            if "403" in str(exc) or "429" in str(exc) or "503" in str(exc):
                summary.blocked = True
                break

    return summary
