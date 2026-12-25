"""Depth Tagger reads. Callers use ReferenceLibrary; this module is internal."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from .acts import CANONICAL_ACTS

_REVIEW_STATUSES: tuple[str, ...] = ("draft", "review_queue", "locked")
_PAGE_STATUSES: frozenset[str] = frozenset({"all", "untagged", *_REVIEW_STATUSES})
_SOURCES: frozenset[str] = frozenset({"all", "shoots", "catalog"})
_CANONICAL_ACT_SQL_LIST = ", ".join(f"'{act}'" for act in CANONICAL_ACTS)
_LOCKED_TRAINING_SQL = (
    "(LOWER(COALESCE(t.review_status, '')) = 'locked' "
    "OR LOWER(COALESCE(t.confidence_tier, '')) = 'locked_human') "
    "AND COALESCE(t.disposition, '') = '' "
    "AND COALESCE(t.quality_tier, '') != 'reject_bad' "
    f"AND COALESCE(t.act_group, '') IN ({_CANONICAL_ACT_SQL_LIST})"
)
# Review status alone is not a depth tag. A blank status coalesced to 'draft'
# matches every row; album progress counts stored tag content on that plate id.
_DEPTH_TAG_PRESENT_SQL = (
    "(t.depth_level IS NOT NULL "
    "OR COALESCE(t.act_group, '') != '' "
    "OR COALESCE(t.act_site, '') != '' "
    "OR COALESCE(t.camera_angle, '') != '' "
    "OR COALESCE(t.quality_tier, '') != '' "
    "OR COALESCE(t.cast_tier, '') != '' OR COALESCE(t.pov, 0) = 1 "
    "OR COALESCE(t.actions_json, '[]') NOT IN ('', '[]') "
    "OR COALESCE(t.notes, '') != '' "
    "OR COALESCE(t.fluid_presence, '') != '' "
    "OR COALESCE(t.disposition, '') != '')"
)
_ACT_LABEL = "COALESCE(NULLIF({column}, ''), 'uncategorized')"
_CATALOG_DEDUPE = (
    "WHERE COALESCE(p.sha256, '') = '' OR p.sha256 NOT IN "
    "(SELECT sha256 FROM shoot_plates WHERE COALESCE(sha256, '') != '')"
)


@dataclass(frozen=True, slots=True)
class PlatePage:
    """Depth Tagger worklist page. Filters do not narrow facets."""

    act_group: str = ""
    shoot_key: str = ""
    profile: str = ""
    has_depth_file: bool = False
    multi_use_only: bool = False
    hide_bursts: bool = False
    reviewed_only: bool = False
    status: str = "all"
    source: str = "all"
    limit: int = 200
    offset: int = 0

    @classmethod
    def from_query(cls, query: Mapping[str, str]) -> PlatePage:
        """Parse a Depth Tagger query string. Raises ValueError on a non-integer limit or offset."""
        raw_status = str(query.get("status_filter") or "").strip().lower()
        if not raw_status:
            is_untagged = str(query.get("untagged_only") or "0") == "1"
            raw_status = "untagged" if is_untagged else "all"
        try:
            limit = int(query.get("limit") or 200)
            offset = int(query.get("offset") or 0)
        except ValueError as exc:
            raise ValueError("Invalid limit/offset") from exc
        return cls(
            act_group=str(query.get("act_group") or "").strip(),
            shoot_key=str(query.get("shoot_key") or "").strip(),
            profile=str(query.get("profile") or "").strip(),
            has_depth_file=str(query.get("has_depth") or "0") == "1",
            multi_use_only=str(query.get("multi_use_only") or "0") == "1",
            hide_bursts=str(query.get("hide_bursts") or "0") == "1",
            reviewed_only=str(query.get("reviewed_only") or "0") == "1",
            status=raw_status,
            source=str(query.get("source") or "all").strip().lower(),
            limit=max(1, min(500, limit)),
            offset=max(0, offset),
        )


@dataclass(frozen=True, slots=True)
class ActGroupCount:
    act_group: str
    count: int


@dataclass(frozen=True, slots=True)
class ShootCount:
    shoot_key: str
    count: int
    profile: str = ""
    cover: str = ""
    tagged_count: int = 0
    locked_count: int = 0


@dataclass(frozen=True, slots=True)
class ProfileCount:
    profile: str
    atlas_linked: bool
    count: int


@dataclass(frozen=True, slots=True)
class DepthTagStats:
    total_tagged: int
    by_depth: dict[str, int]
    by_quality: dict[str, int]
    by_site: dict[str, int]
    by_status: dict[str, int]

    def as_dict(self) -> dict[str, Any]:
        return {
            "total_tagged": self.total_tagged,
            "by_depth": dict(self.by_depth),
            "by_quality": dict(self.by_quality),
            "by_site": dict(self.by_site),
            "by_status": dict(self.by_status),
        }


@dataclass(frozen=True, slots=True)
class DepthTaggerFacets:
    act_groups: tuple[ActGroupCount, ...]
    shoots: tuple[ShootCount, ...]
    profiles: tuple[ProfileCount, ...]
    triage_stats: dict[str, int]
    stats: DepthTagStats


@dataclass(frozen=True, slots=True)
class TaggerPlate:
    id: str
    source_table: str
    shoot_key: str
    act_group: str | None
    visual_act: str | None
    plate_file: str | None
    pose_file: str | None
    depth_file: str | None
    sha256: str | None
    act_site: str | None
    depth_level: int | None
    camera_angle: str | None
    quality_tier: str | None
    notes: str | None
    annotations_json: str | None
    review_status: str
    locked_export_file: str
    confirmed_secondary_acts_json: str
    resolved_profile: str
    atlas_linked: int
    atlas_slug: str
    secondary_acts_json: str
    cpu_triage_flag: str
    laplacian_var: float | None
    training_act: str | None = None
    human_act: str | None = None
    confidence_tier: str = ""
    fluid_presence: str = ""
    disposition: str = ""
    insertion_site: str = ""
    cast_scale: str = ""
    fluid_sources: str = ""
    fluid_amount: str = ""
    cast_tier: str = ""
    actions: list[str] = field(default_factory=list)
    pov: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class TaggerPlatePage:
    count: int
    plates: tuple[TaggerPlate, ...]


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone()
    return row is not None


def _clamp_page(limit: int, offset: int) -> tuple[int, int]:
    return max(1, min(500, int(limit))), max(0, int(offset))


def load_depth_tag_stats(conn: sqlite3.Connection) -> DepthTagStats:
    """Roll up plate_depth_tags. A blank review status counts as draft."""
    total = int(conn.execute("SELECT COUNT(*) FROM plate_depth_tags").fetchone()[0])
    by_depth = {str(level): 0 for level in range(1, 6)}
    for row in conn.execute(
        "SELECT depth_level, COUNT(*) AS n FROM plate_depth_tags "
        "WHERE depth_level IS NOT NULL GROUP BY depth_level"
    ):
        key = str(row["depth_level"])
        if key in by_depth:
            by_depth[key] = int(row["n"])
    by_quality: dict[str, int] = {}
    for row in conn.execute(
        "SELECT quality_tier, COUNT(*) AS n FROM plate_depth_tags "
        "WHERE COALESCE(quality_tier, '') != '' GROUP BY quality_tier"
    ):
        by_quality[str(row["quality_tier"])] = int(row["n"])
    by_site: dict[str, int] = {}
    for row in conn.execute(
        "SELECT act_site, COUNT(*) AS n FROM plate_depth_tags "
        "WHERE COALESCE(act_site, '') != '' GROUP BY act_site"
    ):
        by_site[str(row["act_site"])] = int(row["n"])
    by_status = {status: 0 for status in _REVIEW_STATUSES}
    for row in conn.execute(
        "SELECT COALESCE(NULLIF(review_status, ''), 'draft') AS st, COUNT(*) AS n "
        "FROM plate_depth_tags GROUP BY st"
    ):
        key = str(row["st"])
        if key in by_status:
            by_status[key] = int(row["n"])
    return DepthTagStats(
        total_tagged=total,
        by_depth=by_depth,
        by_quality=by_quality,
        by_site=by_site,
        by_status=by_status,
    )


def load_tagger_facets(conn: sqlite3.Connection) -> DepthTaggerFacets:
    """Global Depth Tagger facets. Page filters do not apply."""
    has_shoots = _table_exists(conn, "shoot_plates")
    has_catalog = _table_exists(conn, "plates")
    group_counts: dict[str, int] = {}
    if has_shoots:
        label = _ACT_LABEL.format(column="act_group")
        for row in conn.execute(
            f"SELECT {label} AS ag, COUNT(*) AS n FROM shoot_plates GROUP BY ag"
        ):
            group_counts[str(row["ag"])] = group_counts.get(str(row["ag"]), 0) + int(row["n"])
    if has_catalog:
        label = _ACT_LABEL.format(column="p.act_group")
        dedupe = _CATALOG_DEDUPE if has_shoots else ""
        for row in conn.execute(
            f"SELECT {label} AS ag, COUNT(*) AS n FROM plates p {dedupe} GROUP BY ag"
        ):
            group_counts[str(row["ag"])] = group_counts.get(str(row["ag"]), 0) + int(row["n"])
    act_groups = tuple(
        ActGroupCount(act_group=name, count=count)
        for name, count in sorted(group_counts.items(), key=lambda item: (-item[1], item[0]))
    )

    shoots: tuple[ShootCount, ...] = ()
    if has_shoots:
        columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(shoot_plates)")}
        profile_sql = (
            "(SELECT s2.atlas_profile FROM shoot_plates s2 "
            "WHERE s2.shoot_key = sp.shoot_key AND TRIM(COALESCE(s2.atlas_profile, '')) != '' "
            "GROUP BY s2.atlas_profile ORDER BY COUNT(*) DESC, s2.atlas_profile ASC LIMIT 1)"
            if "atlas_profile" in columns
            else "''"
        )
        has_depth_tags = _table_exists(conn, "plate_depth_tags")
        tagged_sql = (
            "COALESCE((SELECT COUNT(DISTINCT s4.id) FROM shoot_plates s4 "
            "JOIN plate_depth_tags t ON t.plate_id = s4.id "
            "WHERE s4.shoot_key = sp.shoot_key "
            f"AND {_DEPTH_TAG_PRESENT_SQL}), 0)"
            if has_depth_tags
            else "0"
        )
        locked_sql = (
            "COALESCE((SELECT COUNT(DISTINCT s5.id) FROM shoot_plates s5 "
            "JOIN plate_depth_tags t ON t.plate_id = s5.id "
            "WHERE s5.shoot_key = sp.shoot_key "
            f"AND {_DEPTH_TAG_PRESENT_SQL} "
            "AND LOWER(COALESCE(t.review_status, '')) = 'locked'), 0)"
            if has_depth_tags
            else "0"
        )
        shoots = tuple(
            ShootCount(
                shoot_key=str(row["shoot_key"] or ""),
                count=int(row["n"]),
                profile=str(row["profile"] or ""),
                cover=str(row["cover"] or ""),
                tagged_count=int(row["tagged_n"] or 0),
                locked_count=int(row["locked_n"] or 0),
            )
            for row in conn.execute(
                "SELECT sp.shoot_key, COUNT(*) AS n, "
                f"{profile_sql} AS profile, "
                "(SELECT s3.plate_file FROM shoot_plates s3 "
                "WHERE s3.shoot_key = sp.shoot_key AND TRIM(COALESCE(s3.plate_file, '')) != '' "
                "ORDER BY s3.id LIMIT 1) AS cover, "
                f"{tagged_sql} AS tagged_n, "
                f"{locked_sql} AS locked_n "
                "FROM shoot_plates sp GROUP BY sp.shoot_key "
                "ORDER BY n DESC, sp.shoot_key ASC"
            )
        )

    profiles: list[ProfileCount] = []
    triage_stats: dict[str, int] = {}
    if _table_exists(conn, "plate_metadata_audit"):
        for row in conn.execute(
            """
            SELECT resolved_profile, MAX(atlas_linked) AS atlas_linked,
                   COUNT(DISTINCT sha256) AS n
            FROM plate_metadata_audit
            WHERE COALESCE(resolved_profile, '') != ''
            GROUP BY resolved_profile
            ORDER BY n DESC, resolved_profile ASC
            LIMIT 60
            """
        ):
            profiles.append(
                ProfileCount(
                    profile=str(row["resolved_profile"]),
                    atlas_linked=bool(row["atlas_linked"]),
                    count=int(row["n"]),
                )
            )
        for row in conn.execute(
            """
            SELECT COALESCE(NULLIF(cpu_triage_flag, ''), 'keep') AS flag,
                   COUNT(DISTINCT sha256) AS n
            FROM plate_metadata_audit
            GROUP BY flag
            """
        ):
            triage_stats[str(row["flag"])] = int(row["n"])

    return DepthTaggerFacets(
        act_groups=act_groups,
        shoots=shoots,
        profiles=tuple(profiles),
        triage_stats=triage_stats,
        stats=load_depth_tag_stats(conn),
    )


def _validated_page(query: PlatePage) -> PlatePage:
    if query.source not in _SOURCES:
        raise ValueError(f"Invalid source {query.source!r}")
    if query.status not in _PAGE_STATUSES:
        raise ValueError(f"Invalid status {query.status!r}")
    limit, offset = _clamp_page(query.limit, query.offset)
    if limit == query.limit and offset == query.offset:
        return query
    return PlatePage(
        act_group=query.act_group,
        shoot_key=query.shoot_key,
        profile=query.profile,
        has_depth_file=query.has_depth_file,
        multi_use_only=query.multi_use_only,
        hide_bursts=query.hide_bursts,
        reviewed_only=query.reviewed_only,
        status=query.status,
        source=query.source,
        limit=limit,
        offset=offset,
    )


def _read_actions(raw: str | None) -> list[str]:
    try:
        actions = json.loads(raw or "[]")
    except ValueError:
        return []
    return actions if isinstance(actions, list) and all(isinstance(a, str) for a in actions) else []


def load_tagger_plates(conn: sqlite3.Connection, query: PlatePage) -> TaggerPlatePage:
    """One Depth Tagger page. count is the page length."""
    page = _validated_page(query)
    has_shoots = _table_exists(conn, "shoot_plates")
    has_catalog = _table_exists(conn, "plates")
    union_parts: list[str] = []
    if page.source in ("all", "shoots") and has_shoots:
        union_parts.append(
            """
            SELECT sp.id, 'shoot_plates' AS source_table, sp.shoot_key,
                   sp.act_group, sp.visual_act, sp.plate_file,
                   sp.pose_file, sp.depth_file, sp.sha256
            FROM shoot_plates sp
            """
        )
    if page.source in ("all", "catalog") and has_catalog and not page.shoot_key:
        dedupe = _CATALOG_DEDUPE if (page.source == "all" and has_shoots) else ""
        union_parts.append(
            f"""
            SELECT p.id, 'plates' AS source_table,
                   COALESCE(p.source_profile, '') AS shoot_key,
                   p.act_group, p.visual_act, p.plate_file,
                   p.pose_file, p.depth_file, p.sha256
            FROM plates p
            {dedupe}
            """
        )
    if not union_parts:
        return TaggerPlatePage(count=0, plates=())

    clauses: list[str] = []
    params: list[Any] = []
    if page.act_group == "uncategorized":
        clauses.append(
            "(u.act_group IS NULL OR u.act_group = '' OR u.act_group = 'uncategorized')"
        )
    elif page.act_group:
        clauses.append("u.act_group = ?")
        params.append(page.act_group)
    if page.shoot_key:
        clauses.append("u.shoot_key = ?")
        params.append(page.shoot_key)
    if page.has_depth_file:
        clauses.append("COALESCE(u.depth_file, '') != ''")
    if page.profile == "atlas_only":
        clauses.append("COALESCE(ma.atlas_linked, 0) = 1")
    elif page.profile:
        clauses.append("ma.resolved_profile = ?")
        params.append(page.profile)
    if page.multi_use_only:
        clauses.append("COALESCE(ma.is_multi_use, 0) = 1")
    if page.hide_bursts:
        clauses.append("COALESCE(ma.cpu_triage_flag, 'keep') != 'near_dup_burst'")
    if page.reviewed_only:
        clauses.append(f"({_LOCKED_TRAINING_SQL})")
    if page.status == "untagged":
        clauses.append("t.plate_id IS NULL")
    elif page.status in _REVIEW_STATUSES:
        clauses.append("t.review_status = ?")
        params.append(page.status)
    has_audit_file = False
    if _table_exists(conn, "plate_metadata_audit"):
        audit_cols = {
            str(r[1]) for r in conn.execute("PRAGMA table_info(plate_metadata_audit)").fetchall()
        }
        has_audit_file = "plate_file" in audit_cols

    audit_on = (
        "ma.plate_id = u.id "
        "OR (COALESCE(u.plate_file, '') != '' "
        "    AND COALESCE(ma.plate_file, '') = u.plate_file "
        "    AND NOT EXISTS (SELECT 1 FROM unified u3 WHERE u3.id = ma.plate_id))"
        if has_audit_file
        else "ma.plate_id = u.id"
    )

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"""
        WITH unified AS (
            {" UNION ALL ".join(union_parts)}
        ),
        matched_tags AS (
            SELECT u.source_table AS _u_tbl,
                   u.id AS _u_id,
                   t.plate_id,
                   t.act_group,
                   t.act_site,
                   t.depth_level,
                   t.camera_angle,
                   t.quality_tier,
                   t.disposition,
                   t.fluid_presence,
                   t.insertion_site,
                   t.cast_scale,
                   t.fluid_sources,
                   t.fluid_amount, t.cast_tier, t.actions_json, t.pov,
                   t.notes,
                   t.annotations_json,
                   t.review_status,
                   t.confidence_tier,
                   t.locked_export_file,
                   t.confirmed_secondary_acts_json,
                   ROW_NUMBER() OVER (
                       PARTITION BY u.source_table, u.id
                       ORDER BY (t.plate_id = u.id) DESC,
                                (t.review_status = 'locked') DESC,
                                t.updated_at DESC
                   ) AS _rn
            FROM unified u
            JOIN plate_depth_tags t
              ON t.plate_id = u.id
              OR (
                  COALESCE(u.plate_file, '') != ''
                  AND t.plate_file = u.plate_file
                  AND NOT EXISTS (SELECT 1 FROM unified u2 WHERE u2.id = t.plate_id)
              )
        ),
        matched_audit AS (
            SELECT u.source_table AS _u_tbl,
                   u.id AS _u_id,
                   ma.resolved_profile,
                   ma.atlas_linked,
                   ma.atlas_slug,
                   ma.secondary_acts_json,
                   ma.is_multi_use,
                   ma.cpu_triage_flag,
                   ma.laplacian_var,
                   ROW_NUMBER() OVER (
                       PARTITION BY u.source_table, u.id
                       ORDER BY (ma.plate_id = u.id) DESC,
                                ma.updated_at DESC
                   ) AS _rn
            FROM unified u
            JOIN plate_metadata_audit ma
              ON {audit_on}
        )
        SELECT u.id, u.source_table, u.shoot_key, u.act_group,
               u.visual_act, u.plate_file, u.pose_file, u.depth_file,
               u.sha256, t.act_site, t.depth_level, t.camera_angle,
               t.quality_tier, t.notes, t.annotations_json,
               COALESCE(t.review_status, '') AS review_status,
               COALESCE(t.confidence_tier, '') AS confidence_tier,
               CASE WHEN {_LOCKED_TRAINING_SQL} THEN t.act_group ELSE NULL END AS training_act,
               t.act_group AS human_act, t.cast_tier, t.actions_json, t.pov,
               COALESCE(t.locked_export_file, '') AS locked_export_file,
               COALESCE(t.confirmed_secondary_acts_json, '[]')
                   AS confirmed_secondary_acts_json,
               COALESCE(t.fluid_presence, '') AS fluid_presence,
               COALESCE(t.disposition, '') AS disposition,
               COALESCE(t.insertion_site, '') AS insertion_site,
               COALESCE(t.cast_scale, '') AS cast_scale,
               COALESCE(t.fluid_sources, '') AS fluid_sources,
               COALESCE(t.fluid_amount, '') AS fluid_amount,
               COALESCE(ma.resolved_profile, '') AS resolved_profile,
               COALESCE(ma.atlas_linked, 0) AS atlas_linked,
               COALESCE(ma.atlas_slug, '') AS atlas_slug,
               COALESCE(ma.secondary_acts_json, '[]') AS secondary_acts_json,
               COALESCE(ma.cpu_triage_flag, 'keep') AS cpu_triage_flag,
               ma.laplacian_var
        FROM unified u
        LEFT JOIN matched_tags t
               ON t._u_tbl = u.source_table AND t._u_id = u.id AND t._rn = 1
        LEFT JOIN matched_audit ma
               ON ma._u_tbl = u.source_table AND ma._u_id = u.id AND ma._rn = 1
        {where}
        ORDER BY COALESCE(u.depth_file, '') != '' DESC,
                 u.shoot_key, u.id
        LIMIT ? OFFSET ?
    """
    plates = tuple(
        TaggerPlate(
            id=str(row["id"]),
            source_table=str(row["source_table"]),
            shoot_key=str(row["shoot_key"] or ""),
            act_group=row["act_group"],
            visual_act=row["visual_act"],
            plate_file=row["plate_file"],
            pose_file=row["pose_file"],
            depth_file=row["depth_file"],
            sha256=row["sha256"],
            act_site=row["act_site"],
            depth_level=row["depth_level"],
            camera_angle=row["camera_angle"],
            quality_tier=row["quality_tier"],
            notes=row["notes"],
            annotations_json=row["annotations_json"],
            review_status=str(row["review_status"] or ""),
            locked_export_file=str(row["locked_export_file"] or ""),
            confirmed_secondary_acts_json=str(row["confirmed_secondary_acts_json"] or "[]"),
            resolved_profile=str(row["resolved_profile"] or ""),
            atlas_linked=int(row["atlas_linked"] or 0),
            atlas_slug=str(row["atlas_slug"] or ""),
            secondary_acts_json=str(row["secondary_acts_json"] or "[]"),
            cpu_triage_flag=str(row["cpu_triage_flag"] or "keep"),
            laplacian_var=row["laplacian_var"],
            training_act=row["training_act"],
            human_act=row["human_act"],
            confidence_tier=str(row["confidence_tier"] or ""),
            fluid_presence=str(row["fluid_presence"] or ""),
            disposition=str(row["disposition"] or ""),
            insertion_site=str(row["insertion_site"] or ""),
            cast_scale=str(row["cast_scale"] or ""),
            cast_tier=str(row["cast_tier"] or ""),
            actions=_read_actions(row["actions_json"]),
            pov=bool(row["pov"]),
            fluid_sources=str(row["fluid_sources"] or ""),
            fluid_amount=str(row["fluid_amount"] or ""),
        )
        for row in conn.execute(sql, [*params, page.limit, page.offset])
    )
    return TaggerPlatePage(count=len(plates), plates=plates)
