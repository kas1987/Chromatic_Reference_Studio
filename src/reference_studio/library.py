"""Deep read/write module for the Reference Library curation lifecycle (`ADR-0001`)."""

from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PIL import Image

from .acts import CANONICAL_ACTS
from .path_guard import (
    normalize_relative_posix,
    safe_output_path,
    validate_relative_path,
)
from .tagger_query import (
    DepthTaggerFacets,
    DepthTagStats,
    PlatePage,
    TaggerPlatePage,
    load_depth_tag_stats,
    load_tagger_facets,
    load_tagger_plates,
)

ACT_SITES: tuple[str, ...] = (
    "vaginal_single",
    "anal_single",
    "oral_single",
    "multi_site",
    "non_penetrative",
)
CAMERA_ANGLES: tuple[str, ...] = (
    "pov",
    "doggy_rear",
    "side_profile",
    "front_missionary",
    "cowgirl_top",
    "closeup_macro",
)
QUALITY_TIERS: tuple[str, ...] = (
    "gold_reference",
    "studio_ok",
    "lived_in_accurate",
    "occluded_skip",
    "reject_bad",
)
REVIEW_STATUSES: tuple[str, ...] = ("draft", "review_queue", "locked")
_MAX_MASK_B64_BYTES = 16 * 1024 * 1024
_MAX_MASK_PIXELS = 16_777_216
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

_DEPTH_TAG_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS plate_depth_tags (
    plate_id TEXT PRIMARY KEY,
    source_table TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    plate_file TEXT NOT NULL,
    act_group TEXT,
    act_site TEXT,
    depth_level INTEGER CHECK (depth_level IS NULL OR depth_level BETWEEN 1 AND 5),
    camera_angle TEXT,
    quality_tier TEXT,
    notes TEXT,
    annotations_json TEXT,
    insertion_mask_file TEXT,
    shaft_mask_file TEXT,
    fluid_mask_file TEXT,
    avoid_mask_file TEXT,
    review_status TEXT NOT NULL DEFAULT 'draft',
    locked_export_file TEXT,
    confirmed_secondary_acts_json TEXT DEFAULT '[]',
    fluid_presence TEXT,
    disposition TEXT,
    corrected_tags_json TEXT DEFAULT '[]',
    depth_verdict TEXT,
    outline_verdict TEXT,
    written_by TEXT NOT NULL DEFAULT 'human_tagger',
    source_evidence TEXT NOT NULL DEFAULT '',
    confidence_tier TEXT NOT NULL DEFAULT 'verified_cpu',
    supersedes_id TEXT,
    updated_at TEXT NOT NULL
);
"""

_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("shaft_mask_file", "TEXT DEFAULT ''"),
    ("review_status", "TEXT NOT NULL DEFAULT 'draft'"),
    ("locked_export_file", "TEXT DEFAULT ''"),
    ("confirmed_secondary_acts_json", "TEXT DEFAULT '[]'"),
    ("fluid_presence", "TEXT DEFAULT ''"),
    ("disposition", "TEXT DEFAULT ''"),
    ("corrected_tags_json", "TEXT DEFAULT '[]'"),
    ("depth_verdict", "TEXT DEFAULT ''"),
    ("outline_verdict", "TEXT DEFAULT ''"),
    ("written_by", "TEXT NOT NULL DEFAULT 'human_tagger'"),
    ("source_evidence", "TEXT NOT NULL DEFAULT ''"),
    ("confidence_tier", "TEXT NOT NULL DEFAULT 'verified_cpu'"),
    ("supersedes_id", "TEXT"),
    ("insertion_site", "TEXT"),
    ("cast_scale", "TEXT"),
    ("fluid_sources", "TEXT"),
    ("fluid_amount", "TEXT"),
    ("cast_tier", "TEXT"),
    ("actions_json", "TEXT DEFAULT '[]'"),
    ("pov", "INTEGER DEFAULT 0"),
)

_CANONICAL_ACTS = CANONICAL_ACTS
_DEPTH_ACTS = frozenset({"oral", "one_site_penetration", "multi_insertion"})
_FLUID_PRESENCE = frozenset({"none", "visible", "subject"})
_DISPOSITIONS = frozenset({"reject", "archive"})
_INSERTION_SITES = frozenset({"vaginal", "anal"})
_CAST_SCALES = frozenset({"couple", "small", "gang", "crowd"})
_FLUID_SOURCES = frozenset({"single", "multi", "extreme"})
_FLUID_AMOUNTS = frozenset({"normal", "excess"})
_DEFAULT_CAST_TIERS = frozenset({"solo", "partner", "multi"})
_DEFAULT_ACTION_TAGS = frozenset(
    {
        "masturbation",
        "toy",
        "handjob",
        "footjob",
        "blowjob",
        "cunnilingus",
        "rimming",
        "vaginal",
        "anal",
        "fisting",
        "dp",
        "dap",
        "dvp",
        "tp",
        "facial",
        "creampie",
        "swallow",
        "squirt",
    }
)


def _load_plate_facets_contract() -> tuple[frozenset[str], frozenset[str]]:
    """Load cast tiers and action tags from contracts/plate_facets.json with fallback."""
    contract_path = (
        Path(__file__).resolve().parents[2] / "contracts" / "plate_facets.json"
    )
    try:
        payload = json.loads(contract_path.read_text(encoding="utf-8"))
        facets = payload.get("facets") or {}
        cast_vals = (facets.get("cast") or {}).get("values")
        action_vals = (facets.get("actions") or {}).get("values")
        if (
            isinstance(cast_vals, dict)
            and set(cast_vals) == _DEFAULT_CAST_TIERS
            and isinstance(action_vals, list)
            and all(isinstance(a, str) for a in action_vals)
            and set(action_vals) == _DEFAULT_ACTION_TAGS
        ):
            return frozenset(cast_vals), frozenset(action_vals)
    except (OSError, ValueError, AttributeError):
        pass
    return _DEFAULT_CAST_TIERS, _DEFAULT_ACTION_TAGS


CAST_TIERS, ACTION_TAGS = _load_plate_facets_contract()


def _clean_actions(raw: Any) -> list[str]:
    if isinstance(raw, str):
        if raw.lstrip().startswith("["):
            try:
                raw = json.loads(raw)
            except ValueError as exc:
                raise ValueError("invalid actions JSON") from exc
        else:
            raw = raw.split(",") if raw.strip() else []
    if not isinstance(raw, list) or not all(isinstance(a, str) for a in raw):
        raise ValueError("actions must be a list of strings")
    actions = list(dict.fromkeys(a.strip() for a in raw))
    if any(a not in ACTION_TAGS for a in actions):
        raise ValueError("invalid actions")
    return actions


def _clean_pov(raw: Any) -> bool:
    if isinstance(raw, str):
        raw = raw.strip().lower()
    if not isinstance(raw, (str, int)):
        raise ValueError("invalid pov")
    if raw in (True, "1", "true"):
        return True
    if raw in (False, "0", "false"):
        return False
    raise ValueError("invalid pov")


_AUDIT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("plate_file", "TEXT NOT NULL DEFAULT ''"),
    ("dhash_hex", "TEXT DEFAULT ''"),
    ("near_dup_of", "TEXT DEFAULT ''"),
    ("laplacian_var", "REAL"),
    ("cpu_triage_flag", "TEXT DEFAULT 'keep'"),
)

_SHOOTS_PROVENANCE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("source", "TEXT NOT NULL DEFAULT ''"),
    ("external_gallery_id", "TEXT NOT NULL DEFAULT ''"),
    ("external_url", "TEXT NOT NULL DEFAULT ''"),
    ("channel", "TEXT NOT NULL DEFAULT ''"),
    ("external_tags_json", "TEXT NOT NULL DEFAULT '[]'"),
)


def _legal_depths_for_site(act_site: str) -> tuple[int, ...] | None:
    """Depths the tagger UI allows for an anatomical site. None means 1..5 only."""
    if not act_site:
        return None
    if act_site == "non_penetrative":
        return (1,)
    if act_site == "oral_single":
        return (1, 2, 3)
    return (1, 2, 3, 4, 5)


def _blocked_secondary_acts(act_site: str, primary: str) -> frozenset[str]:
    """Secondary acts the tagger UI blocks for this site and Human Act."""
    blocked: set[str] = set()
    if primary:
        blocked.add(primary)
    if not act_site or act_site in ("non_penetrative", "oral_single"):
        blocked.update(("one_site_penetration", "multi_insertion"))
    elif act_site in ("vaginal_single", "anal_single"):
        blocked.add("multi_insertion")
    elif act_site == "multi_site":
        blocked.add("one_site_penetration")
    return frozenset(blocked)


def _png_ihdr_size(blob: bytes) -> tuple[int | None, int | None]:
    """Read PNG width and height from IHDR without decoding pixels."""
    if len(blob) < 24 or blob[12:16] != b"IHDR":
        return None, None
    width = int.from_bytes(blob[16:20], "big")
    height = int.from_bytes(blob[20:24], "big")
    return width, height


def default_ref_lib_root() -> Path:
    """Resolve `REFERENCE_LIBRARY_ROOT` or `D:/.116_Ref_Media`."""
    env_root = os.environ.get("REFERENCE_LIBRARY_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser().resolve()
    anchor = Path(__file__).resolve().anchor or "D:\\"
    return (Path(anchor) / ".116_Ref_Media").resolve()


def default_shoots_db() -> Path:
    """Resolve `D:/.102_Chromatic_Tele/.80_DBs/pipeline/reference_shoots.db` from drive anchor."""
    anchor = Path(__file__).resolve().anchor or "D:\\"
    return (
        Path(anchor)
        / ".102_Chromatic_Tele"
        / ".80_DBs"
        / "pipeline"
        / "reference_shoots.db"
    ).resolve()


def _plate_id_is_live(conn: sqlite3.Connection, plate_id: str) -> bool:
    """True when plate_id still exists on a catalog table."""
    for table in ("shoot_plates", "plates"):
        if not _table_exists(conn, table):
            continue
        hit = conn.execute(
            f"SELECT 1 FROM {table} WHERE id = ? LIMIT 1",
            (plate_id,),
        ).fetchone()
        if hit is not None:
            return True
    return False


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone()
    return row is not None


def _review_card_is_clear(*values: Any) -> bool:
    return all(value is None for value in values)


def is_training_act_locked(review_status: Any, confidence_tier: Any) -> bool:
    """Return True iff a human review row passes the ADR-0004 Training Act lock gate."""
    status = str(review_status or "").strip().lower()
    tier = str(confidence_tier or "").strip().lower()
    return status == "locked" or tier == "locked_human"


def resolve_training_act(
    *,
    act_group: Any,
    review_status: Any,
    confidence_tier: Any,
    disposition: Any = None,
    quality_tier: Any = None,
) -> str | None:
    """Resolve a plate's Training Act strictly from a locked, non-rejected human review."""
    if not is_training_act_locked(review_status, confidence_tier):
        return None
    disp = str(disposition or "").strip().lower()
    if disp:
        return None
    qtier = str(quality_tier or "").strip().lower()
    if qtier == "reject_bad":
        return None
    act = str(act_group or "").strip()
    return act if act in _CANONICAL_ACTS else None


def _training_act(human: dict[str, Any] | None) -> str | None:
    if not human:
        return None
    return resolve_training_act(
        act_group=human.get("corrected_act_group"),
        review_status=human.get("review_status"),
        confidence_tier=human.get("confidence_tier"),
        disposition=human.get("disposition"),
        quality_tier=human.get("quality_tier"),
    )


def _has_facet_label(human: dict[str, Any] | None) -> bool:
    """True when a human row carries cast, actions, or pov without a locked Training Act."""
    if not human:
        return False
    if not is_training_act_locked(human.get("review_status"), human.get("confidence_tier")):
        return False
    if human.get("quality_tier") == "reject_bad" or human.get("disposition"):
        return False
    if str(human.get("cast_tier") or "").strip():
        return True
    actions = human.get("actions")
    if isinstance(actions, list) and actions:
        return True
    return bool(human.get("pov"))


def _primary_act(mix: dict[str, int]) -> str | None:
    if not mix:
        return None
    return max(
        mix,
        key=lambda act: (
            mix[act],
            -_CANONICAL_ACTS.index(act) if act in _CANONICAL_ACTS else 0,
        ),
    )


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            rows.append(parsed)
    return rows


class ReferenceLibrary:
    """Single deep module owning read/write operations on `reference_library.db`."""

    def __init__(
        self,
        ref_lib_root: Path | None = None,
        db_path: Path | None = None,
    ) -> None:
        self.ref_lib_root = (
            Path(ref_lib_root).resolve()
            if ref_lib_root is not None
            else default_ref_lib_root()
        )
        self.db_path = (
            Path(db_path).resolve()
            if db_path is not None
            else safe_output_path(self.ref_lib_root, "reference_library.db")
        )
        self._legacy_imported = False

    @property
    def review_dir(self) -> Path:
        return safe_output_path(self.ref_lib_root, "prototypes/act_depth_review")

    @property
    def coverage_jsonl_path(self) -> Path:
        return (
            self.ref_lib_root
            / "prototypes"
            / "profile_coverage"
            / "profile_coverage.jsonl"
        )

    def connect(self) -> sqlite3.Connection:
        """Open a WAL SQLite connection with a 15s busy timeout."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    def ensure_schema(self, conn: sqlite3.Connection | None = None) -> None:
        """Idempotently create or migrate curation, audit, and archive tables."""
        owns_conn = conn is None
        active = self.connect() if conn is None else conn
        try:
            active.executescript(_DEPTH_TAG_SCHEMA_SQL)
            existing_tags = {
                str(r[1])
                for r in active.execute(
                    "PRAGMA table_info(plate_depth_tags)"
                ).fetchall()
            }
            for col_name, col_def in _MIGRATION_COLUMNS:
                if col_name not in existing_tags:
                    active.execute(
                        f"ALTER TABLE plate_depth_tags ADD COLUMN {col_name} {col_def}"
                    )
                    existing_tags.add(col_name)
            if {"act_site", "depth_level", "quality_tier", "review_status"}.issubset(
                existing_tags
            ):
                active.execute(
                    "CREATE INDEX IF NOT EXISTS idx_depth_tags_query "
                    "ON plate_depth_tags(act_site, depth_level, quality_tier, review_status)"
                )
            if "plate_file" in existing_tags:
                active.execute(
                    "CREATE INDEX IF NOT EXISTS idx_depth_tags_plate_file "
                    "ON plate_depth_tags(plate_file)"
                )

            active.execute("""
                CREATE TABLE IF NOT EXISTS plate_metadata_audit (
                    plate_id TEXT PRIMARY KEY,
                    source_table TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    plate_file TEXT NOT NULL DEFAULT '',
                    resolved_profile TEXT,
                    atlas_slug TEXT,
                    atlas_linked INTEGER NOT NULL DEFAULT 0,
                    lora_linked INTEGER NOT NULL DEFAULT 0,
                    primary_act_group TEXT,
                    secondary_acts_json TEXT NOT NULL DEFAULT '[]',
                    is_multi_use INTEGER NOT NULL DEFAULT 0,
                    has_depth INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL DEFAULT ''
                )
                """)
            existing_audit = {
                str(r[1])
                for r in active.execute(
                    "PRAGMA table_info(plate_metadata_audit)"
                ).fetchall()
            }
            for col_name, col_def in _AUDIT_COLUMNS:
                if col_name not in existing_audit:
                    active.execute(
                        f"ALTER TABLE plate_metadata_audit ADD COLUMN {col_name} {col_def}"
                    )
                    existing_audit.add(col_name)
            active.execute(
                "CREATE INDEX IF NOT EXISTS idx_meta_audit_triage "
                "ON plate_metadata_audit(cpu_triage_flag, sha256)"
            )
            if "plate_file" in existing_audit:
                active.execute(
                    "CREATE INDEX IF NOT EXISTS idx_meta_audit_plate_file "
                    "ON plate_metadata_audit(plate_file)"
                )
            if {"primary_act_group", "is_multi_use", "atlas_linked"}.issubset(
                existing_audit
            ):
                active.execute(
                    "CREATE INDEX IF NOT EXISTS idx_meta_audit_act "
                    "ON plate_metadata_audit(primary_act_group, is_multi_use, atlas_linked)"
                )

            active.execute("""
                CREATE TABLE IF NOT EXISTS archived_plates_log (
                    archive_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    plate_id TEXT NOT NULL,
                    source_table TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    original_rel_path TEXT NOT NULL,
                    archived_rel_path TEXT NOT NULL,
                    row_json TEXT NOT NULL,
                    extra_tags_json TEXT NOT NULL DEFAULT '[]',
                    sidecars_json TEXT NOT NULL DEFAULT '[]',
                    manifest_path TEXT NOT NULL,
                    archived_at TEXT NOT NULL
                )
                """)
            active.execute(
                "CREATE INDEX IF NOT EXISTS idx_archived_plates_lookup "
                "ON archived_plates_log(source_table, plate_id, sha256)"
            )
            if _table_exists(active, "shoots"):
                existing_shoots = {
                    str(r[1])
                    for r in active.execute("PRAGMA table_info(shoots)").fetchall()
                }
                for col_name, col_def in _SHOOTS_PROVENANCE_COLUMNS:
                    if col_name not in existing_shoots:
                        active.execute(
                            f"ALTER TABLE shoots ADD COLUMN {col_name} {col_def}"
                        )
                        existing_shoots.add(col_name)
                if {"source", "external_gallery_id"}.issubset(existing_shoots):
                    active.execute(
                        "CREATE INDEX IF NOT EXISTS idx_shoots_external_gallery "
                        "ON shoots(source, external_gallery_id)"
                    )
                if "shoot_key" in existing_shoots:
                    active.execute(
                        "CREATE INDEX IF NOT EXISTS idx_shoots_shoot_key "
                        "ON shoots(shoot_key)"
                    )
            if owns_conn:
                active.commit()
        finally:
            if owns_conn:
                active.close()

    def _resolve_plate_identity(
        self,
        conn: sqlite3.Connection,
        record_id: str,
        plate_meta_by_id: dict[str, dict[str, Any]] | None = None,
    ) -> tuple[str, str, str, str]:
        """Resolve `(canonical_plate_id, source_table, sha256, plate_file)` for a review ID."""
        for table in ("shoot_plates", "plates"):
            if _table_exists(conn, table):
                row = conn.execute(
                    f"SELECT id, sha256, plate_file FROM {table} WHERE id = ?",
                    (record_id,),
                ).fetchone()
                if row is not None:
                    return (
                        str(row["id"] or record_id),
                        table,
                        str(row["sha256"] or ""),
                        normalize_relative_posix(row["plate_file"]),
                    )
        if plate_meta_by_id and record_id in plate_meta_by_id:
            meta = plate_meta_by_id[record_id]
            paths = meta.get("paths") or {}
            raw_rel = normalize_relative_posix(str(paths.get("raw_rel") or ""))
            if raw_rel:
                for table in ("shoot_plates", "plates"):
                    if _table_exists(conn, table):
                        row = conn.execute(
                            f"SELECT id, sha256, plate_file FROM {table} WHERE plate_file = ?",
                            (raw_rel,),
                        ).fetchone()
                        if row is not None:
                            return (
                                str(row["id"] or record_id),
                                table,
                                str(row["sha256"] or ""),
                                normalize_relative_posix(row["plate_file"]),
                            )
                return (record_id, "act_depth_review", str(meta.get("sha256") or ""), raw_rel)
            return (record_id, "act_depth_review", str(meta.get("sha256") or ""), record_id)
        return (record_id, "act_depth_review", "", record_id)

    @staticmethod
    def _find_existing_depth_tag(
        conn: sqlite3.Connection,
        *,
        plate_id: str,
        record_id: str,
        plate_file: str,
    ) -> sqlite3.Row | None:
        for candidate_id in (plate_id, record_id):
            if candidate_id:
                row = conn.execute(
                    "SELECT * FROM plate_depth_tags WHERE plate_id = ?",
                    (candidate_id,),
                ).fetchone()
                if row is not None:
                    return row
        clean_file = normalize_relative_posix(plate_file)
        if clean_file:
            return conn.execute(
                "SELECT * FROM plate_depth_tags WHERE plate_file = ? "
                "ORDER BY (review_status = 'locked') DESC, updated_at DESC LIMIT 1",
                (clean_file,),
            ).fetchone()
        return None

    def _upsert_correction(
        self,
        conn: sqlite3.Connection,
        body: dict[str, Any],
        plate_meta_by_id: dict[str, dict[str, Any]] | None = None,
        *,
        preserve_locked: bool = False,
    ) -> tuple[bool, dict[str, Any]]:
        record_id = str(body.get("record_id") or "").strip()
        if not record_id:
            raise ValueError("record_id is required")

        raw_depth = body.get("insertion_depth")
        if raw_depth is None or raw_depth == "":
            depth_level: int | None = None
        else:
            try:
                depth_level = int(raw_depth)
            except (TypeError, ValueError) as exc:
                raise ValueError("insertion_depth must be between 1 and 5") from exc
            if depth_level < 1 or depth_level > 5:
                raise ValueError("insertion_depth must be between 1 and 5")

        canonical_id, source_table, sha256, plate_file = self._resolve_plate_identity(
            conn, record_id, plate_meta_by_id
        )
        existing = self._find_existing_depth_tag(
            conn,
            plate_id=canonical_id,
            record_id=record_id,
            plate_file=plate_file,
        )
        target_plate_id = str(existing["plate_id"]) if existing is not None else canonical_id
        if (
            preserve_locked
            and existing is not None
            and str(existing["review_status"]) == "locked"
        ):
            return (False, {})

        act_group = str(body.get("corrected_act_group") or "").strip() or None
        fluid_presence = str(body.get("fluid_presence") or "").strip() or None
        disposition = str(body.get("disposition") or "").strip() or None
        insertion_site = str(body.get("insertion_site") or "").strip() or None
        cast_scale = str(body.get("cast_scale") or "").strip() or None
        fluid_sources = str(body.get("fluid_sources") or "").strip() or None
        fluid_amount = str(body.get("fluid_amount") or "").strip() or None
        cast_tier = self._clean_choice(body.get("cast_tier"), CAST_TIERS, "cast_tier")
        actions = _clean_actions(body.get("actions", []))
        pov = _clean_pov(body.get("pov", False))
        if disposition:
            cast_tier, actions, pov = None, [], False
            act_group = fluid_presence = depth_level = insertion_site = None
            cast_scale = fluid_sources = fluid_amount = None
        depth_verdict = str(body.get("depth_verdict") or "").strip() or None
        outline_verdict = str(body.get("outline_verdict") or "").strip() or None
        notes = str(body.get("notes") or "").strip() or None
        raw_tags = body.get("corrected_tags") or []
        if isinstance(raw_tags, str):
            corrected_tags = [t.strip() for t in raw_tags.split(",") if t.strip()]
        else:
            corrected_tags = [str(t).strip() for t in raw_tags if str(t).strip()]

        prior_quality = (
            str(existing["quality_tier"] or "") if existing is not None else ""
        )
        if disposition == "reject":
            quality_tier = "reject_bad"
            review_status = "locked"
        elif disposition == "archive":
            quality_tier = "" if prior_quality == "reject_bad" else prior_quality
            review_status = "locked"
        else:
            quality_tier = "" if prior_quality == "reject_bad" else prior_quality
            review_status = "review_queue"

        written_by = str(body.get("written_by") or "human_review").strip()
        source_evidence = str(body.get("source_evidence") or record_id).strip()
        confidence_tier = str(body.get("confidence_tier") or "locked_human").strip()
        supersedes_id = str(body.get("supersedes_id") or record_id).strip()
        saved_at = str(body.get("saved_at") or datetime.now(UTC).isoformat())

        conn.execute(
            """
            INSERT INTO plate_depth_tags (
                plate_id, source_table, sha256, plate_file, act_group,
                depth_level, quality_tier, notes, review_status,
                fluid_presence, disposition, corrected_tags_json,
                depth_verdict, outline_verdict,
                insertion_site, cast_scale, fluid_sources, fluid_amount,
                cast_tier, actions_json, pov,
                written_by, source_evidence, confidence_tier, supersedes_id,
                updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(plate_id) DO UPDATE SET
                act_group = excluded.act_group,
                depth_level = excluded.depth_level,
                quality_tier = excluded.quality_tier,
                notes = excluded.notes,
                review_status = excluded.review_status,
                fluid_presence = excluded.fluid_presence,
                disposition = excluded.disposition,
                corrected_tags_json = excluded.corrected_tags_json,
                depth_verdict = excluded.depth_verdict,
                outline_verdict = excluded.outline_verdict,
                insertion_site = excluded.insertion_site,
                cast_scale = excluded.cast_scale,
                fluid_sources = excluded.fluid_sources,
                fluid_amount = excluded.fluid_amount,
                cast_tier = excluded.cast_tier,
                actions_json = excluded.actions_json,
                pov = excluded.pov,
                written_by = excluded.written_by,
                source_evidence = excluded.source_evidence,
                confidence_tier = excluded.confidence_tier,
                supersedes_id = excluded.supersedes_id,
                updated_at = excluded.updated_at
            """,
            (
                target_plate_id,
                source_table,
                sha256,
                plate_file,
                act_group,
                depth_level,
                quality_tier or None,
                notes,
                review_status,
                fluid_presence,
                disposition,
                json.dumps(corrected_tags, ensure_ascii=False),
                depth_verdict,
                outline_verdict,
                insertion_site,
                cast_scale,
                fluid_sources,
                fluid_amount,
                cast_tier,
                json.dumps(actions, ensure_ascii=False),
                pov,
                written_by,
                source_evidence,
                confidence_tier,
                supersedes_id,
                saved_at,
            ),
        )

        saved_row = {
            "schema": "chromatic.act_depth_correction.v1",
            "written_by": written_by,
            "source_evidence": source_evidence,
            "confidence_tier": confidence_tier,
            "supersedes_id": supersedes_id,
            "record_id": record_id,
            "saved_at": saved_at,
            "corrected_act_group": act_group,
            "insertion_depth": depth_level,
            "fluid_presence": fluid_presence,
            "disposition": disposition,
            "insertion_site": insertion_site,
            "cast_scale": cast_scale,
            "fluid_sources": fluid_sources,
            "fluid_amount": fluid_amount,
            "cast_tier": cast_tier,
            "actions": actions,
            "pov": bool(pov),
            "corrected_tags": corrected_tags,
            "depth_verdict": depth_verdict,
            "outline_verdict": outline_verdict,
            "notes": notes,
        }
        return (True, saved_row)

    def _review_catalog(self) -> dict[str, dict[str, Any]]:
        return {
            str(row.get("record_id")): row
            for row in _load_jsonl(self.review_dir / "act_depth_plates.jsonl")
            if row.get("record_id")
        }

    def _import_legacy_once(self) -> None:
        if self._legacy_imported:
            return
        self.import_legacy_corrections()

    def commit_reviews(self, corrections: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Validate a full review card per plate and write `plate_depth_tags`."""
        if not isinstance(corrections, list):
            raise ValueError("corrections required")
        if not corrections:
            return []
        self._import_legacy_once()
        catalog = self._review_catalog()
        normalized = [
            self._normalize_review_card(body, catalog) for body in corrections
        ]
        shoots = {
            str((catalog.get(row["record_id"]) or {}).get("shoot_key") or "")
            for row in normalized
        }
        if len(shoots) > 1:
            raise ValueError("corrections must belong to one album")
        saved = self._write_review_cards(
            normalized, catalog, partial=False, preserve_locked=False
        )
        self._append_review_audit(saved)
        return saved

    def _normalize_review_card(
        self,
        body: dict[str, Any],
        catalog: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValueError("correction must be an object")
        record_id = str(body.get("record_id") or "").strip()
        if not record_id:
            raise ValueError("record_id is required")
        if record_id not in catalog:
            raise ValueError(f"unknown record_id {record_id}")
        act = self._clean_act(body.get("corrected_act_group"))
        fluid = self._clean_choice(
            body.get("fluid_presence"), _FLUID_PRESENCE, "fluid_presence"
        )
        disposition = self._clean_choice(
            body.get("disposition"), _DISPOSITIONS, "disposition"
        )
        depth = self._clean_depth(body.get("insertion_depth"))
        site = self._clean_choice(
            body.get("insertion_site"), _INSERTION_SITES, "insertion_site"
        )
        scale = self._clean_choice(body.get("cast_scale"), _CAST_SCALES, "cast_scale")
        sources = self._clean_choice(
            body.get("fluid_sources"), _FLUID_SOURCES, "fluid_sources"
        )
        amount = self._clean_choice(
            body.get("fluid_amount"), _FLUID_AMOUNTS, "fluid_amount"
        )
        cast_tier = self._clean_choice(body.get("cast_tier"), CAST_TIERS, "cast_tier")
        actions = _clean_actions(body.get("actions", []))
        pov = _clean_pov(body.get("pov", False))
        if disposition:
            act = None
            fluid = None
            depth = None
            site = None
            scale = None
            sources = None
            amount = None
            cast_tier = None
            actions = []
            pov = False
        elif act is None:
            if any(
                value is not None
                for value in (fluid, depth, site, scale, sources, amount)
            ):
                raise ValueError("Human Act is required")
        else:
            if act == "fluid_result" and fluid != "subject":
                raise ValueError("fluid_result requires fluid presence subject")
            if fluid == "subject" and act != "fluid_result":
                raise ValueError("fluid presence subject requires fluid_result")
            if depth is not None and act not in _DEPTH_ACTS:
                raise ValueError("insertion depth does not apply to this act")
            if site is not None and act != "one_site_penetration":
                raise ValueError("insertion site applies only to one_site_penetration")
            if (sources is None) != (amount is None):
                raise ValueError("fluid volume needs both a source count and an amount")
            if (sources is not None or amount is not None) and fluid not in (
                "visible",
                "subject",
            ):
                raise ValueError(
                    "fluid volume applies only when fluid is visible or the subject"
                )
        raw_tags = body.get("corrected_tags") or []
        if isinstance(raw_tags, str):
            tags = [part.strip() for part in raw_tags.split(",") if part.strip()]
        elif isinstance(raw_tags, list) and all(isinstance(part, str) for part in raw_tags):
            tags = [part.strip() for part in raw_tags if part.strip()]
        else:
            raise ValueError("corrected_tags must be a list of strings")
        return {
            "record_id": record_id,
            "corrected_act_group": act,
            "insertion_depth": depth,
            "fluid_presence": fluid,
            "disposition": disposition,
            "insertion_site": site,
            "cast_scale": scale,
            "fluid_sources": sources,
            "fluid_amount": amount,
            "cast_tier": cast_tier,
            "actions": actions,
            "pov": pov,
            "corrected_tags": tags,
            "depth_verdict": str(body.get("depth_verdict") or "").strip() or None,
            "outline_verdict": str(body.get("outline_verdict") or "").strip() or None,
            "notes": str(body.get("notes") or "").strip() or None,
            "clear": _review_card_is_clear(
                act,
                fluid,
                depth,
                disposition,
                site,
                scale,
                sources,
                amount,
                cast_tier,
                actions or None,
                pov or None,
                tags or None,
                str(body.get("notes") or "").strip() or None,
                str(body.get("depth_verdict") or "").strip() or None,
                str(body.get("outline_verdict") or "").strip() or None,
            ),
        }

    @staticmethod
    def _clean_act(value: Any) -> str | None:
        if value in (None, ""):
            return None
        text = str(value).strip()
        if text not in _CANONICAL_ACTS:
            raise ValueError("invalid corrected_act_group")
        return text

    @staticmethod
    def _clean_choice(value: Any, allowed: frozenset[str], field: str) -> str | None:
        if value in (None, ""):
            return None
        text = str(value).strip()
        if text not in allowed:
            raise ValueError(f"invalid {field}")
        return text

    @staticmethod
    def _clean_depth(value: Any) -> int | None:
        if value in (None, ""):
            return None
        try:
            level = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid insertion_depth") from exc
        if level not in (1, 2, 3, 4, 5):
            raise ValueError("invalid insertion_depth")
        return level

    def _write_review_cards(
        self,
        cards: list[dict[str, Any]],
        catalog: dict[str, dict[str, Any]],
        *,
        partial: bool,
        preserve_locked: bool,
    ) -> list[dict[str, Any]]:
        saved: list[dict[str, Any]] = []
        with self.connect() as conn:
            self.ensure_schema(conn)
            for card in cards:
                wrote = self._write_one_review(
                    conn,
                    card,
                    catalog,
                    partial=partial,
                    preserve_locked=preserve_locked,
                )
                if wrote is not None:
                    saved.append(wrote)
            conn.commit()
        return saved

    def _write_one_review(
        self,
        conn: sqlite3.Connection,
        card: dict[str, Any],
        catalog: dict[str, dict[str, Any]],
        *,
        partial: bool,
        preserve_locked: bool,
    ) -> dict[str, Any] | None:
        record_id = card["record_id"]
        canonical_id, _source_table, _sha, plate_file = self._resolve_plate_identity(
            conn, record_id, catalog
        )
        existing = self._find_existing_depth_tag(
            conn,
            plate_id=canonical_id,
            record_id=record_id,
            plate_file=plate_file,
        )
        if (
            preserve_locked
            and existing is not None
            and str(existing["review_status"]) == "locked"
        ):
            return None
        merged = self._merge_partial(card, existing) if partial else card
        if merged["clear"]:
            if existing is not None and not partial:
                conn.execute(
                    "DELETE FROM plate_depth_tags WHERE plate_id = ?",
                    (str(existing["plate_id"]),),
                )
            elif partial:
                return None
            return self._saved_review_row(
                record_id, merged, datetime.now(UTC).isoformat()
            )
        changed, saved = self._upsert_correction(
            conn, merged, catalog, preserve_locked=False
        )
        if not changed:
            return None
        return saved

    @staticmethod
    def _merge_partial(
        card: dict[str, Any], existing: sqlite3.Row | None
    ) -> dict[str, Any]:
        """Legacy lines omit keys. An omitted key keeps the stored answer."""
        if existing is None:
            merged = dict(card)
        else:
            try:
                tags = json.loads(str(existing["corrected_tags_json"] or "[]"))
            except json.JSONDecodeError:
                tags = []
            try:
                stored_actions = json.loads(str(existing["actions_json"] or "[]"))
            except (json.JSONDecodeError, KeyError, IndexError):
                stored_actions = []
            stored = {
                "corrected_act_group": existing["act_group"] or None,
                "insertion_depth": existing["depth_level"],
                "fluid_presence": existing["fluid_presence"] or None,
                "disposition": existing["disposition"] or None,
                "insertion_site": existing["insertion_site"] or None,
                "cast_scale": existing["cast_scale"] or None,
                "fluid_sources": existing["fluid_sources"] or None,
                "fluid_amount": existing["fluid_amount"] or None,
                "cast_tier": existing["cast_tier"] or None,
                "actions": stored_actions if isinstance(stored_actions, list) else [],
                "pov": bool(existing["pov"] or 0),
                "corrected_tags": tags if isinstance(tags, list) else [],
                "depth_verdict": existing["depth_verdict"] or None,
                "outline_verdict": existing["outline_verdict"] or None,
                "notes": existing["notes"] or None,
            }
            merged = dict(card)
            for key, stored_value in stored.items():
                if key not in card.get("_keys", ()):
                    merged[key] = stored_value
        if merged.get("disposition"):
            merged.update(cast_tier=None, actions=[], pov=False)
        merged["clear"] = _review_card_is_clear(
            merged.get("corrected_act_group"),
            merged.get("fluid_presence"),
            merged.get("insertion_depth"),
            merged.get("disposition"),
            merged.get("insertion_site"),
            merged.get("cast_scale"),
            merged.get("fluid_sources"),
            merged.get("fluid_amount"),
            merged.get("cast_tier"),
            merged.get("actions") or None,
            merged.get("pov") or None,
            merged.get("corrected_tags") or None,
            merged.get("notes") or None,
            merged.get("depth_verdict") or None,
            merged.get("outline_verdict") or None,
        )
        return merged

    def _saved_review_row(
        self, record_id: str, card: dict[str, Any], saved_at: str
    ) -> dict[str, Any]:
        return {
            "schema": "chromatic.act_depth_correction.v1",
            "written_by": "human_review",
            "source_evidence": record_id,
            "confidence_tier": "locked_human",
            "supersedes_id": record_id,
            "record_id": record_id,
            "saved_at": saved_at,
            "corrected_act_group": card.get("corrected_act_group"),
            "insertion_depth": card.get("insertion_depth"),
            "fluid_presence": card.get("fluid_presence"),
            "disposition": card.get("disposition"),
            "insertion_site": card.get("insertion_site"),
            "cast_scale": card.get("cast_scale"),
            "fluid_sources": card.get("fluid_sources"),
            "fluid_amount": card.get("fluid_amount"),
            "cast_tier": card.get("cast_tier"),
            "actions": card.get("actions") or [],
            "pov": bool(card.get("pov")),
            "corrected_tags": card.get("corrected_tags") or [],
            "depth_verdict": card.get("depth_verdict"),
            "outline_verdict": card.get("outline_verdict"),
            "notes": card.get("notes"),
        }

    def _append_review_audit(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        path = safe_output_path(self.review_dir, "act_depth_corrections.jsonl")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                for row in rows:
                    handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            return

    def import_legacy_corrections(self, jsonl_path: Path | None = None) -> int:
        """Import the newest JSONL line per plate. Omitted keys keep the stored answer."""
        self._legacy_imported = True
        target = (
            Path(jsonl_path).resolve()
            if jsonl_path is not None
            else (self.review_dir / "act_depth_corrections.jsonl")
        )
        latest: dict[str, dict[str, Any]] = {}
        for row in _load_jsonl(target):
            rid = str(row.get("record_id") or "").strip()
            if rid:
                latest[rid] = row
        if not latest:
            return 0
        catalog = self._review_catalog()
        imported = 0
        with self.connect() as conn:
            self.ensure_schema(conn)
            for row in latest.values():
                record_id = str(row.get("record_id") or "").strip()
                if record_id not in catalog:
                    continue
                canonical_id, _st, _sha, plate_file = self._resolve_plate_identity(
                    conn, record_id, catalog
                )
                existing = self._find_existing_depth_tag(
                    conn,
                    plate_id=canonical_id,
                    record_id=record_id,
                    plate_file=plate_file,
                )
                if existing is not None:
                    if str(existing["review_status"]) == "locked":
                        continue
                    # The default JSONL doubles as an append-only audit. A restart
                    # must never replay an old answer over newer tagger edits.
                    if jsonl_path is None and (
                        is_training_act_locked(
                            existing["review_status"], existing["confidence_tier"]
                        )
                        or str(row.get("saved_at") or "") <= str(existing["updated_at"] or "")
                    ):
                        continue
                try:
                    card = self._normalize_review_card(row, catalog)
                except ValueError:
                    continue
                card["_keys"] = set(row)
                wrote = self._write_one_review(
                    conn, card, catalog, partial=True, preserve_locked=True
                )
                if wrote is not None:
                    imported += 1
            conn.commit()
        return imported

    def save_review_correction(self, body: dict[str, Any]) -> dict[str, Any]:
        """Save one review card into `plate_depth_tags`."""
        saved = self.commit_reviews([body])
        return saved[0]

    def save_review_corrections(
        self, items: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Atomically save one album of review cards into `plate_depth_tags`."""
        return self.commit_reviews(items)

    def export_reviews_jsonl(
        self, out_path: Path | None = None
    ) -> list[dict[str, Any]]:
        """Dump all human tags/reviews from `plate_depth_tags` (optionally to JSONL)."""
        with self.connect() as conn:
            self.ensure_schema(conn)
            has_shoots = _table_exists(conn, "shoot_plates")
            has_plates = _table_exists(conn, "plates")

            def _sidecar_expr(col: str) -> str:
                parts: list[str] = []
                if has_shoots:
                    parts.append(
                        f"(SELECT sp.{col} FROM shoot_plates sp "
                        "WHERE COALESCE(t.plate_file, '') != '' "
                        "AND sp.plate_file = t.plate_file LIMIT 1)"
                    )
                    parts.append(
                        f"(SELECT sp.{col} FROM shoot_plates sp WHERE sp.id = t.plate_id LIMIT 1)"
                    )
                if has_plates:
                    parts.append(
                        f"(SELECT p.{col} FROM plates p "
                        "WHERE COALESCE(t.plate_file, '') != '' "
                        "AND p.plate_file = t.plate_file LIMIT 1)"
                    )
                    parts.append(
                        f"(SELECT p.{col} FROM plates p WHERE p.id = t.plate_id LIMIT 1)"
                    )
                parts.append("''")
                return f"COALESCE({', '.join(parts)}) AS {col}"

            sidecar_select = ", ".join(
                _sidecar_expr(col) for col in ("depth_file", "pose_file", "outline_file")
            )
            rows = conn.execute(f"""
                SELECT t.*, {sidecar_select}
                FROM plate_depth_tags t
                ORDER BY t.updated_at DESC
                """).fetchall()
            records = [dict(r) for r in rows]

        if out_path is not None:
            dest = Path(out_path).resolve()
            dest.parent.mkdir(parents=True, exist_ok=True)
            lines = [json.dumps(rec, ensure_ascii=False) for rec in records]
            dest.write_text(
                "\n".join(lines) + ("\n" if lines else ""), encoding="utf-8"
            )
        return records

    def _resolve_maps_by_sha(
        self,
        conn: sqlite3.Connection,
        sha256: str,
        pose: str = "",
        depth: str = "",
        outline: str = "",
    ) -> tuple[str, str, str]:
        """Fill missing pose/depth/outline paths by content SHA-256 across library tables."""
        clean_sha = str(sha256 or "").strip()
        if not clean_sha or (pose and depth and outline):
            return (pose, depth, outline)
        for table in ("shoot_plates", "plates"):
            if not _table_exists(conn, table):
                continue
            for r in conn.execute(
                f"SELECT pose_file, depth_file, outline_file FROM {table} WHERE sha256 = ?",
                (clean_sha,),
            ).fetchall():
                pose = pose or str(r["pose_file"] or "").strip()
                depth = depth or str(r["depth_file"] or "").strip()
                outline = outline or str(r["outline_file"] or "").strip()
                if pose and depth and outline:
                    return (pose, depth, outline)
        return (pose, depth, outline)

    def promote_to_anchor(
        self,
        plate_id: str,
        *,
        source_table: str = "shoot_plates",
    ) -> dict[str, Any]:
        """Explicitly promote a Pool Plate (`shoot_plates`) into Anchor Plates (`plates`)."""
        clean_id = str(plate_id or "").strip()
        if not clean_id:
            raise ValueError("plate_id is required")

        with self.connect() as conn:
            self.ensure_schema(conn)
            if source_table == "plates" and _table_exists(conn, "plates"):
                existing_anchor = conn.execute(
                    "SELECT id, act_group FROM plates WHERE id = ?",
                    (clean_id,),
                ).fetchone()
                if existing_anchor is not None:
                    return {
                        "ok": True,
                        "promoted": False,
                        "already_exists": True,
                        "anchor_id": str(existing_anchor["id"]),
                        "act_group": str(existing_anchor["act_group"]),
                    }

            if not _table_exists(conn, "shoot_plates"):
                raise ValueError("shoot_plates table is missing")
            sp = conn.execute(
                "SELECT * FROM shoot_plates WHERE id = ?", (clean_id,)
            ).fetchone()
            if sp is None:
                raise ValueError(f"Unknown Pool Plate {clean_id!r}")

            if not _table_exists(conn, "plates"):
                raise ValueError("plates table is missing")

            sha = str(sp["sha256"] or "").strip()
            sp_plate_file = normalize_relative_posix(sp["plate_file"])
            tag = self._find_existing_depth_tag(
                conn,
                plate_id=clean_id,
                record_id=clean_id,
                plate_file=sp_plate_file,
            )
            act_group = (
                resolve_training_act(
                    act_group=tag["act_group"],
                    review_status=tag["review_status"],
                    confidence_tier=tag["confidence_tier"],
                    disposition=tag["disposition"],
                    quality_tier=tag["quality_tier"],
                )
                if tag is not None
                else None
            )
            if act_group is None:
                raise ValueError("plate has no Training Act")
            if sha:
                dup = conn.execute(
                    "SELECT id, act_group FROM plates WHERE sha256 = ?",
                    (sha,),
                ).fetchone()
                if dup is not None:
                    return {
                        "ok": True,
                        "promoted": False,
                        "already_exists": True,
                        "anchor_id": str(dup["id"]),
                        "act_group": str(dup["act_group"]),
                    }

            if _table_exists(conn, "act_groups"):
                conn.execute(
                    "INSERT OR IGNORE INTO act_groups (act_group, target_min, target_max) "
                    "VALUES (?, 3, 5)",
                    (act_group,),
                )

            from .organize import compute_canonical_slug

            existing_slug = str(sp["canonical_slug"] or "").strip()
            if existing_slug:
                slug = existing_slug
                anchor_id = existing_slug
            else:
                entry = {
                    "axes": {
                        "act_group": act_group,
                        "visual_act": str(sp["visual_act"] or "plate"),
                        "framing": "frame",
                    },
                    "act": act_group,
                }
                _group, slug = compute_canonical_slug(
                    entry,
                    sha or clean_id,
                    seen_slugs=set(),
                )
                anchor_id = slug
            suffix = 1
            base_slug = slug
            while (
                conn.execute(
                    "SELECT 1 FROM plates WHERE id = ?", (anchor_id,)
                ).fetchone()
                is not None
                or conn.execute(
                    "SELECT 1 FROM plates WHERE canonical_slug = ?", (slug,)
                ).fetchone()
                is not None
            ):
                suffix += 1
                slug = f"{base_slug}_{suffix}"
                anchor_id = slug

            pose_file, depth_file, outline_file = self._resolve_maps_by_sha(
                conn,
                sha,
                pose=str(sp["pose_file"] or ""),
                depth=str(sp["depth_file"] or ""),
                outline=str(sp["outline_file"] or ""),
            )

            conn.execute(
                """
                INSERT INTO plates (
                    id, canonical_slug, act_group, visual_act,
                    plate_file, pose_file, depth_file, outline_file,
                    sha256, source_profile
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    anchor_id,
                    slug,
                    act_group,
                    str(sp["visual_act"] or ""),
                    str(sp["plate_file"] or ""),
                    pose_file,
                    depth_file,
                    outline_file,
                    sha,
                    str(sp["atlas_profile"] or ""),
                ),
            )
            conn.commit()
            return {
                "ok": True,
                "promoted": True,
                "already_exists": False,
                "anchor_id": anchor_id,
                "act_group": act_group,
            }

    def load_coverage(
        self,
        atlas_root: Path | None = None,
        *,
        refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """Load Profile Coverage rows from JSONL cache or compute live from SQLite."""
        if not refresh and atlas_root is None and self.coverage_jsonl_path.is_file():
            return _load_jsonl(self.coverage_jsonl_path)
        if not self.db_path.is_file():
            return []
        with self.connect() as conn:
            if not _table_exists(conn, "act_groups"):
                return _load_jsonl(self.coverage_jsonl_path)
        from .coverage import load_library_coverage

        return load_library_coverage(self.db_path, atlas_root)

    def load_review_albums(self) -> list[dict[str, Any]]:
        """Load album stamps plus the Training Act mix counted from reviewed plates."""
        albums = _load_jsonl(self.review_dir / "act_depth_albums.jsonl")
        mix_by_shoot: dict[str, dict[str, int]] = {}
        facet_only_by_shoot: dict[str, int] = {}
        for plate in self.load_review_plates():
            act = plate.get("training_act")
            shoot = str(plate.get("shoot_key") or "")
            if not shoot:
                continue
            if act:
                bucket = mix_by_shoot.setdefault(shoot, {})
                bucket[str(act)] = bucket.get(str(act), 0) + 1
            elif _has_facet_label(plate.get("human")):
                facet_only_by_shoot[shoot] = facet_only_by_shoot.get(shoot, 0) + 1
        for album in albums:
            shoot_key = str(album.get("shoot_key") or "")
            mix = mix_by_shoot.get(shoot_key, {})
            facet_only = facet_only_by_shoot.get(shoot_key, 0)
            album["machine_primary_act_group"] = album.get("primary_act_group")
            album["corrected_act_mix"] = mix
            album["facet_only_labeled_count"] = facet_only
            album["corrected_primary_act_group"] = _primary_act(mix)
        return albums

    def load_review_plates(
        self,
        *,
        act: str = "",
        shoot: str = "",
        flag: str = "",
    ) -> list[dict[str, Any]]:
        """Merge machine-tagged `/review` plates with canonical SQLite human corrections."""
        self._import_legacy_once()
        raw_plates = _load_jsonl(self.review_dir / "act_depth_plates.jsonl")
        if not raw_plates:
            return []

        by_plate_id: dict[str, dict[str, Any]] = {}
        by_plate_file: dict[str, dict[str, Any]] = {}
        if self.db_path.is_file():
            with self.connect() as conn:
                if _table_exists(conn, "plate_depth_tags"):
                    self.ensure_schema(conn)
                    for r in conn.execute("SELECT * FROM plate_depth_tags").fetchall():
                        rec = dict(r)
                        by_plate_id[str(rec["plate_id"])] = rec
                        pf = normalize_relative_posix(rec.get("plate_file"))
                        if pf:
                            by_plate_file[pf] = rec

        merged: list[dict[str, Any]] = []
        for row in raw_plates:
            if act and row.get("act_group") != act:
                continue
            if shoot and row.get("shoot_key") != shoot:
                continue
            if flag and flag not in (row.get("flags") or []):
                continue
            rid = str(row.get("record_id") or "")
            raw_rel = normalize_relative_posix(
                str(((row.get("paths") or {}).get("raw_rel")) or "")
            )
            tag_row = by_plate_id.get(rid) or (by_plate_file.get(raw_rel) if raw_rel else None)
            human: dict[str, Any] | None = None
            if tag_row is not None:
                try:
                    corr_tags = json.loads(
                        str(tag_row.get("corrected_tags_json") or "[]")
                    )
                except json.JSONDecodeError:
                    corr_tags = []
                try:
                    plate_actions = json.loads(
                        str(tag_row.get("actions_json") or "[]")
                    )
                except json.JSONDecodeError:
                    plate_actions = []
                human = {
                    "record_id": rid,
                    "corrected_act_group": tag_row.get("act_group") or None,
                    "insertion_depth": tag_row.get("depth_level"),
                    "fluid_presence": tag_row.get("fluid_presence") or None,
                    "disposition": tag_row.get("disposition") or None,
                    "insertion_site": tag_row.get("insertion_site") or None,
                    "cast_scale": tag_row.get("cast_scale") or None,
                    "fluid_sources": tag_row.get("fluid_sources") or None,
                    "fluid_amount": tag_row.get("fluid_amount") or None,
                    "cast_tier": tag_row.get("cast_tier") or None,
                    "actions": plate_actions if isinstance(plate_actions, list) else [],
                    "pov": bool(tag_row.get("pov") or 0),
                    "corrected_tags": corr_tags if isinstance(corr_tags, list) else [],
                    "depth_verdict": tag_row.get("depth_verdict") or None,
                    "outline_verdict": tag_row.get("outline_verdict") or None,
                    "notes": tag_row.get("notes") or None,
                    "review_status": tag_row.get("review_status") or "draft",
                    "quality_tier": tag_row.get("quality_tier") or None,
                    "written_by": tag_row.get("written_by") or "human_review",
                    "confidence_tier": tag_row.get("confidence_tier") or "verified_cpu",
                    "saved_at": tag_row.get("updated_at") or "",
                }
            merged.append(
                {
                    "record_id": rid,
                    "shoot_key": row.get("shoot_key"),
                    "act_group": row.get("act_group"),
                    "visual_act": row.get("visual_act"),
                    "beat_id": row.get("beat_id"),
                    "surface_stage": row.get("surface_stage"),
                    "tags": row.get("tags") or [],
                    "lanes": row.get("lanes") or [],
                    "flags": row.get("flags") or [],
                    "paths": row.get("paths") or {},
                    "metrics": row.get("metrics") or {},
                    "album_uniqueness": row.get("album_uniqueness") or {},
                    "system": {
                        "act_group": row.get("act_group"),
                        "visual_act": row.get("visual_act"),
                        "tags": row.get("tags") or [],
                        "flags": row.get("flags") or [],
                        "confidence_tier": row.get("confidence_tier"),
                        "written_by": row.get("written_by"),
                    },
                    "human": human,
                    "training_act": _training_act(human),
                }
            )
        return merged

    def depth_tagger_filters(self) -> DepthTaggerFacets:
        """Global Depth Tagger facets and depth-tag stats. Does not scan a plate page."""
        self.ensure_schema()
        conn = self.connect()
        try:
            return load_tagger_facets(conn)
        finally:
            conn.close()

    def depth_tagger_plates(self, query: PlatePage | None = None) -> TaggerPlatePage:
        """One Depth Tagger page. count is the page length, not the match total."""
        self.ensure_schema()
        page = query if query is not None else PlatePage()
        conn = self.connect()
        try:
            return load_tagger_plates(conn, page)
        finally:
            conn.close()

    def depth_tag_stats(self) -> DepthTagStats:
        """Depth-tag rollup returned with a tag write. A blank review status counts as draft."""
        self.ensure_schema()
        conn = self.connect()
        try:
            return load_depth_tag_stats(conn)
        finally:
            conn.close()

    def resolve_media_path(self, rel: str) -> Path:
        """Resolve a relative library image path safely via `path_guard`."""
        resolved, _ = validate_relative_path(rel, self.ref_lib_root)
        if not resolved.is_file():
            raise FileNotFoundError(rel)
        return resolved

    @staticmethod
    def _decode_mask_png(payload: str) -> bytes | None:
        raw = str(payload or "").strip()
        if not raw:
            return None
        if raw.startswith("data:image"):
            parts = raw.split(",", 1)
            if len(parts) != 2:
                return None
            raw = parts[1]
        if len(raw) > _MAX_MASK_B64_BYTES:
            return None
        try:
            blob = base64.b64decode(raw, validate=True)
        except Exception:
            return None
        if not blob.startswith(_PNG_MAGIC):
            return None
        width, height = _png_ihdr_size(blob)
        if (
            width is None
            or height is None
            or width < 1
            or height < 1
            or width * height > _MAX_MASK_PIXELS
        ):
            return None
        try:
            with Image.open(io.BytesIO(blob)) as im:
                if im.format != "PNG":
                    return None
                im.load()
                gray = im.convert("L")
                out = io.BytesIO()
                gray.save(out, format="PNG")
                return out.getvalue()
        except Exception:
            return None

    @staticmethod
    def _atomic_write_bytes(dest: Path, raw: bytes) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=dest.parent, prefix=f".tmp_{dest.stem}_", suffix=".png"
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
            os.replace(tmp_path, dest)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    def materialize_user_reviewed_link(
        self,
        plate_file: str,
        act_site: str,
        act_group: str,
        quality_tier: str,
        stem: str,
    ) -> str:
        """Hardlink (or copy) a locked source plate into user_reviewed/<bucket>/."""
        src_path, _ = validate_relative_path(plate_file, self.ref_lib_root)
        if not src_path.is_file():
            raise FileNotFoundError(f"Source plate not found: {plate_file}")
        if quality_tier == "reject_bad":
            bucket = "_rejected"
        else:
            raw_bucket = (act_site or act_group or "general").strip()
            bucket = "".join(
                c if c.isalnum() or c in ("_", "-") else "_" for c in raw_bucket
            )
        ext = src_path.suffix.lower()
        if ext not in {".jpg", ".jpeg", ".webp", ".png", ".bmp", ".tif", ".tiff"}:
            raise ValueError("Unsupported plate file extension")
        rel_dest = f"user_reviewed/{bucket}/{stem}{ext}"
        dest_path = safe_output_path(self.ref_lib_root, rel_dest)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        if dest_path.exists():
            try:
                if os.path.samefile(src_path, dest_path):
                    return rel_dest
            except OSError:
                pass
        # Stage new link/copy before replacing dest_path so a failed relock keeps prior export.
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{stem}_",
            suffix=f"{ext}.tmp",
            dir=str(dest_path.parent),
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        tmp_path.unlink(missing_ok=True)
        try:
            try:
                os.link(src_path, tmp_path)
            except OSError:
                shutil.copy2(src_path, tmp_path)
            os.replace(tmp_path, dest_path)
        finally:
            tmp_path.unlink(missing_ok=True)
        return rel_dest

    def commit_depth_tag(self, body: dict[str, Any]) -> dict[str, Any]:
        """Validate a Depth Tagger write, persist masks + row, optionally lock-export."""
        if not isinstance(body, dict):
            raise ValueError("tag body must be an object")
        self.ensure_schema()

        plate_id = str(body.get("plate_id") or "").strip()
        source_table = str(body.get("source_table") or "shoot_plates").strip()
        sha256 = str(body.get("sha256") or "").strip()
        plate_file = normalize_relative_posix(str(body.get("plate_file") or "").strip())
        if plate_file:
            safe_output_path(self.ref_lib_root, plate_file)
        if not plate_id or not plate_file:
            raise ValueError("Missing plate_id or plate_file")

        raw_depth = body.get("depth_level")
        depth_level: int | None = None
        if raw_depth is not None and raw_depth != "":
            try:
                depth_level = int(raw_depth)
            except (TypeError, ValueError) as exc:
                raise ValueError("depth_level must be 1..5") from exc
            if depth_level < 1 or depth_level > 5:
                raise ValueError("depth_level must be 1..5")

        act_site = str(body.get("act_site") or "").strip()
        if act_site and act_site not in ACT_SITES:
            raise ValueError(f"Invalid act_site {act_site!r}")
        legal_depths = _legal_depths_for_site(act_site)
        if depth_level is not None and legal_depths is not None and depth_level not in legal_depths:
            raise ValueError(f"depth_level {depth_level} is not legal for {act_site}")
        camera_angle = str(body.get("camera_angle") or "").strip()
        if camera_angle and camera_angle not in CAMERA_ANGLES:
            raise ValueError(f"Invalid camera_angle {camera_angle!r}")
        quality_tier = str(body.get("quality_tier") or "").strip()
        if quality_tier and quality_tier not in QUALITY_TIERS:
            raise ValueError(f"Invalid quality_tier {quality_tier!r}")
        review_status = str(body.get("review_status") or "draft").strip().lower()
        if review_status not in REVIEW_STATUSES:
            raise ValueError(f"Invalid review_status {review_status!r}")

        # act_group is the machine suggestion. Only an explicit human field can lock it.
        act_group = ""
        notes = str(body.get("notes") or "").strip()
        raw_anns = body.get("annotations_json", [])
        anns_str = raw_anns if isinstance(raw_anns, str) else json.dumps(raw_anns)
        has_sec_field = "confirmed_secondary_acts_json" in body
        raw_sec = body.get("confirmed_secondary_acts_json", [])
        if has_sec_field:
            parsed_sec: Any = raw_sec
            if isinstance(raw_sec, str):
                try:
                    parsed_sec = json.loads(raw_sec)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        "confirmed_secondary_acts_json must be a JSON list"
                    ) from exc
            if not isinstance(parsed_sec, list):
                raise ValueError("confirmed_secondary_acts_json must be a JSON list")
            sec_list = parsed_sec
        else:
            sec_list = []
        clean_sec = [
            str(s).strip() for s in sec_list if str(s).strip() in CANONICAL_ACTS
        ]
        sec_str_payload = json.dumps(sorted(set(clean_sec)))

        stem = re.sub(r"[^A-Za-z0-9_-]+", "_", plate_id).strip("._-") or "plate"
        saved_masks: dict[str, str] = {}

        now_iso = datetime.now(UTC).isoformat()
        conn = self.connect()
        try:
            existing = conn.execute(
                """
                SELECT plate_id, insertion_mask_file, shaft_mask_file, fluid_mask_file,
                       avoid_mask_file, locked_export_file,
                       confirmed_secondary_acts_json, act_group,
                       fluid_presence, disposition, insertion_site, cast_scale,
                       fluid_sources, fluid_amount, cast_tier, actions_json, pov
                FROM plate_depth_tags
                WHERE plate_id = ?
                   OR (COALESCE(plate_file, '') != '' AND plate_file = ?)
                ORDER BY (plate_id = ?) DESC, updated_at DESC
                LIMIT 1
                """,
                (plate_id, plate_file, plate_id),
            ).fetchone()
            if existing is not None and str(existing["plate_id"]) != plate_id:
                if _plate_id_is_live(conn, str(existing["plate_id"])):
                    raise ValueError(
                        f"tag matches a different live plate {existing['plate_id']}"
                    )
                existing = None
            target_plate_id = plate_id
            sec_str = (
                sec_str_payload
                if has_sec_field
                else (
                    str(existing["confirmed_secondary_acts_json"] or "[]")
                    if existing
                    else "[]"
                )
            )

            def _opt_choice(key: str, allowed: frozenset[str]) -> str | None:
                """None = omitted (keep stored); '' = clear; else validated value."""
                if key not in body:
                    return None
                text = str(body.get(key) or "").strip()
                if not text:
                    return ""
                if text not in allowed:
                    raise ValueError(f"Invalid {key} {text!r}")
                return text

            # Human Act card is checked before any mask or lock file is touched.
            # Omitted act keeps the stored Human Act. An explicit empty string clears it.
            corrected_act = str(body.get("corrected_act_group") or "").strip()
            if "human_act" in body and str(body.get("human_act") or "").strip():
                human_act = str(body.get("human_act") or "").strip()
            elif "corrected_act_group" in body and corrected_act:
                human_act = corrected_act
            elif "human_act" in body or "corrected_act_group" in body:
                human_act = ""
            else:
                human_act = None
            if human_act:
                if human_act not in CANONICAL_ACTS:
                    raise ValueError(f"Invalid human_act {human_act!r}")
                act_group = human_act
            elif human_act == "":
                act_group = ""
            elif existing is not None:
                act_group = str(existing["act_group"] or "").strip()

            fluid_presence = _opt_choice("fluid_presence", _FLUID_PRESENCE)
            disposition = _opt_choice("disposition", _DISPOSITIONS)
            insertion_site = _opt_choice("insertion_site", _INSERTION_SITES)
            cast_scale = _opt_choice("cast_scale", _CAST_SCALES)
            fluid_sources = _opt_choice("fluid_sources", _FLUID_SOURCES)
            fluid_amount = _opt_choice("fluid_amount", _FLUID_AMOUNTS)
            cast_tier = self._clean_choice(body.get("cast_tier"), CAST_TIERS, "cast_tier")

            def _resolve(val: str | None, col: str) -> str:
                if val is not None:
                    return val
                if existing is not None:
                    return str(existing[col] or "").strip()
                return ""

            fluid_presence_v = _resolve(fluid_presence, "fluid_presence")
            disposition_v = _resolve(disposition, "disposition")
            insertion_site_v = _resolve(insertion_site, "insertion_site")
            cast_scale_v = _resolve(cast_scale, "cast_scale")
            fluid_sources_v = _resolve(fluid_sources, "fluid_sources")
            fluid_amount_v = _resolve(fluid_amount, "fluid_amount")
            cast_tier_v = _resolve(
                (cast_tier or "") if "cast_tier" in body else None, "cast_tier"
            )
            if "actions" in body:
                actions_str_v = json.dumps(_clean_actions(body["actions"]))
            else:
                actions_str_v = str(existing["actions_json"] or "[]") if existing else "[]"
            if "pov" in body:
                pov_v = int(_clean_pov(body["pov"]))
            else:
                pov_v = int(existing["pov"] or 0) if existing else 0

            if disposition_v:
                act_group = ""
                fluid_presence_v = insertion_site_v = cast_scale_v = ""
                fluid_sources_v = fluid_amount_v = cast_tier_v = ""
                actions_str_v = "[]"
                pov_v = 0
            elif act_group == "fluid_result" and fluid_presence_v != "subject":
                raise ValueError("fluid_result requires fluid presence subject")
            elif fluid_presence_v == "subject" and act_group != "fluid_result":
                raise ValueError("fluid presence subject requires fluid_result")
            if insertion_site_v and act_group != "one_site_penetration":
                raise ValueError("insertion site applies only to one_site_penetration")
            if (fluid_sources_v or fluid_amount_v) and fluid_presence_v not in (
                "visible",
                "subject",
            ):
                raise ValueError(
                    "fluid volume applies only when fluid is visible or the subject"
                )
            if bool(fluid_sources_v) != bool(fluid_amount_v):
                raise ValueError("fluid volume needs both a source count and an amount")
            if review_status == "locked" and not disposition_v:
                if act_group not in CANONICAL_ACTS:
                    raise ValueError("lock requires a canonical Human Act")
            try:
                secondary_acts = json.loads(sec_str)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    "confirmed_secondary_acts_json must be a JSON list"
                ) from exc
            if not isinstance(secondary_acts, list):
                raise ValueError("confirmed_secondary_acts_json must be a JSON list")
            blocked_secondary = _blocked_secondary_acts(act_site, act_group)
            illegal_secondary = next(
                (str(act) for act in secondary_acts if str(act) in blocked_secondary),
                "",
            )
            if illegal_secondary:
                raise ValueError(
                    f"secondary act {illegal_secondary} is not legal for this site"
                )

            mask_specs = (
                ("insertion_mask_data_url", "insertion", "insertion_mask_file"),
                ("shaft_mask_data_url", "shaft", "shaft_mask_file"),
                ("fluid_mask_data_url", "fluid", "fluid_mask_file"),
                ("avoid_mask_data_url", "avoid", "avoid_mask_file"),
            )
            prepared_masks: dict[str, bytes | None] = {}
            for key, suffix, _col in mask_specs:
                if key not in body:
                    continue
                payload = str(body.get(key) or "").strip()
                if not payload:
                    prepared_masks[suffix] = None
                    continue
                png_bytes = self._decode_mask_png(payload)
                if png_bytes is None:
                    raise ValueError(f"Invalid PNG data URL for {key}")
                prepared_masks[suffix] = png_bytes

            final_masks: dict[str, str] = {}
            stale_files: list[str] = []
            for key, suffix, col in mask_specs:
                old_rel = str(existing[col] or "").strip() if existing else ""
                if key not in body:
                    final_masks[suffix] = old_rel
                    continue
                png_bytes = prepared_masks[suffix]
                if png_bytes is not None:
                    rel_mask = f"maps/depth_tags/{stem}_{suffix}.png"
                    mask_target = safe_output_path(self.ref_lib_root, rel_mask)
                    self._atomic_write_bytes(mask_target, png_bytes)
                    saved_masks[suffix] = rel_mask
                    final_masks[suffix] = rel_mask
                else:
                    final_masks[suffix] = ""
                    if old_rel:
                        stale_files.append(old_rel)
                    stale_files.append(f"maps/depth_tags/{stem}_{suffix}.png")

            old_locked = (
                str(existing["locked_export_file"] or "").strip() if existing else ""
            )
            effective_plate_file = plate_file
            if review_status == "locked":
                locked_export_file = self.materialize_user_reviewed_link(
                    plate_file,
                    act_site,
                    act_group,
                    quality_tier,
                    stem,
                )
            else:
                locked_export_file = ""
            if old_locked and old_locked != locked_export_file:
                stale_files.append(old_locked)

            rejected_lock = quality_tier == "reject_bad" or bool(disposition_v)
            confidence_tier = (
                "locked_human"
                if review_status == "locked" and not rejected_lock
                else "verified_cpu"
            )
            supersedes_id = str(existing["plate_id"]) if existing is not None else ""

            conn.execute(
                """
                INSERT INTO plate_depth_tags (
                    plate_id, source_table, sha256, plate_file, act_group,
                    act_site, depth_level, camera_angle, quality_tier, notes,
                    annotations_json, insertion_mask_file, shaft_mask_file,
                    fluid_mask_file, avoid_mask_file, review_status,
                    locked_export_file, confirmed_secondary_acts_json,
                    fluid_presence, disposition, insertion_site, cast_scale,
                    fluid_sources, fluid_amount, cast_tier, actions_json, pov,
                    written_by, source_evidence, confidence_tier, supersedes_id,
                    updated_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                ON CONFLICT(plate_id) DO UPDATE SET
                    source_table = excluded.source_table,
                    sha256 = excluded.sha256,
                    plate_file = excluded.plate_file,
                    act_group = excluded.act_group,
                    act_site = excluded.act_site,
                    depth_level = excluded.depth_level,
                    camera_angle = excluded.camera_angle,
                    quality_tier = excluded.quality_tier,
                    notes = excluded.notes,
                    annotations_json = excluded.annotations_json,
                    insertion_mask_file = excluded.insertion_mask_file,
                    shaft_mask_file = excluded.shaft_mask_file,
                    fluid_mask_file = excluded.fluid_mask_file,
                    avoid_mask_file = excluded.avoid_mask_file,
                    review_status = excluded.review_status,
                    locked_export_file = excluded.locked_export_file,
                    confirmed_secondary_acts_json = excluded.confirmed_secondary_acts_json,
                    fluid_presence = excluded.fluid_presence,
                    disposition = excluded.disposition,
                    insertion_site = excluded.insertion_site,
                    cast_scale = excluded.cast_scale,
                    fluid_sources = excluded.fluid_sources,
                    fluid_amount = excluded.fluid_amount,
                    cast_tier = excluded.cast_tier,
                    actions_json = excluded.actions_json,
                    pov = excluded.pov,
                    written_by = excluded.written_by,
                    source_evidence = excluded.source_evidence,
                    confidence_tier = excluded.confidence_tier,
                    supersedes_id = excluded.supersedes_id,
                    updated_at = excluded.updated_at
                """,
                (
                    target_plate_id,
                    source_table,
                    sha256,
                    effective_plate_file,
                    act_group,
                    act_site,
                    depth_level,
                    camera_angle,
                    quality_tier,
                    notes,
                    anns_str,
                    final_masks["insertion"],
                    final_masks["shaft"],
                    final_masks["fluid"],
                    final_masks["avoid"],
                    review_status,
                    locked_export_file,
                    sec_str,
                    fluid_presence_v,
                    disposition_v,
                    insertion_site_v,
                    cast_scale_v,
                    fluid_sources_v,
                    fluid_amount_v,
                    cast_tier_v,
                    actions_str_v,
                    pov_v,
                    "human_tagger",
                    plate_id,
                    confidence_tier,
                    supersedes_id,
                    now_iso,
                ),
            )
            conn.commit()
            for rel in stale_files:
                try:
                    # A persisted relative path cannot authorize arbitrary deletion.
                    candidate = safe_output_path(self.ref_lib_root, rel)
                    parts = candidate.relative_to(self.ref_lib_root.resolve()).parts
                    if len(parts) != 3:
                        continue
                    if parts[:2] == ("maps", "depth_tags"):
                        if parts[-1] not in {f"{stem}_{suffix}.png" for _, suffix, _ in mask_specs}:
                            continue
                    elif parts[0] == "user_reviewed":
                        if candidate.stem != stem or candidate.suffix.lower() not in {
                            ".jpg", ".jpeg", ".webp", ".png", ".bmp", ".tif", ".tiff"
                        }:
                            continue
                    else:
                        continue
                    candidate.unlink(missing_ok=True)
                except (ValueError, OSError):
                    pass
        finally:
            conn.close()

        stats = self.depth_tag_stats()
        return {
            "ok": True,
            "plate_id": plate_id,
            "review_status": review_status,
            "locked_export_file": locked_export_file,
            "saved_masks": saved_masks,
            "stats": stats.as_dict(),
        }
