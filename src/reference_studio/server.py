"""Unified :8199 Reference Studio server (Depth Tagger + Act-Depth Review)."""

from __future__ import annotations

import argparse
import asyncio
import base64
import inspect
import io
import json
import os
import shutil
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from aiohttp import web
from PIL import Image

from .acts import CANONICAL_ACTS
from .library import ReferenceLibrary, default_ref_lib_root
from .path_guard import PathTraversalError, is_loopback_remote, validate_relative_path
from .route_helpers import ALLOWED_IMAGE_EXTENSIONS, error_response_for, parse_json_object

WEB_DIR = Path(__file__).resolve().parent / "web"

ACT_SITES: tuple[str, ...] = (
    "vaginal_single",
    "anal_single",
    "oral_single",
    "multi_site",
    "non_penetrative",
)

DEPTH_LEVELS: dict[int, str] = {
    1: "1 · All out / no penetration",
    2: "2 · Tip / start of insertion",
    3: "3 · Head in / 1/4–1/2 depth",
    4: "4 · 3/4 to full insertion",
    5: "5 · Full insertion / hilt maxed",
}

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
SECONDARY_ACT_OPTIONS: tuple[str, ...] = CANONICAL_ACTS

_MAX_MASK_B64_BYTES = 16 * 1024 * 1024


def ensure_depth_tags_schema(db_path: Path) -> None:
    """Create or migrate plate_depth_tags, plate_metadata_audit, and archive tables."""
    ReferenceLibrary(db_path=db_path).ensure_schema()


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
        blob = base64.b64decode(raw, validate=False)
        with Image.open(io.BytesIO(blob)) as im:
            gray = im.convert("L")
            out = io.BytesIO()
            gray.save(out, format="PNG")
            return out.getvalue()
    except Exception:
        return None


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


def _materialize_user_reviewed_link(
    resolved_ref: Path,
    plate_file: str,
    act_site: str,
    act_group: str,
    quality_tier: str,
    stem: str,
) -> str:
    """Hardlink (or copy) a locked source plate into user_reviewed/<bucket>/ non-destructively."""
    src_path, _ = validate_relative_path(plate_file, resolved_ref)
    if not src_path.is_file():
        raise FileNotFoundError(f"Source plate not found: {plate_file}")
    if quality_tier == "reject_bad":
        bucket = "_rejected"
    else:
        raw_bucket = (act_site or act_group or "general").strip()
        bucket = "".join(c if c.isalnum() or c in ("_", "-") else "_" for c in raw_bucket)
    ext = src_path.suffix.lower() or ".jpg"
    rel_dest = f"user_reviewed/{bucket}/{stem}{ext}"
    dest_path, _ = validate_relative_path(rel_dest, resolved_ref)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if dest_path.exists():
        try:
            if os.path.samefile(src_path, dest_path):
                return rel_dest
        except OSError:
            pass
        dest_path.unlink(missing_ok=True)
    try:
        os.link(src_path, dest_path)
    except OSError:
        shutil.copy2(src_path, dest_path)
    return rel_dest


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone()
    return row is not None


def _query_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    total = conn.execute("SELECT COUNT(*) FROM plate_depth_tags").fetchone()[0]
    by_depth = {str(d): 0 for d in range(1, 6)}
    for row in conn.execute(
        "SELECT depth_level, COUNT(*) AS n FROM plate_depth_tags "
        "WHERE depth_level IS NOT NULL GROUP BY depth_level"
    ):
        by_depth[str(row["depth_level"])] = int(row["n"])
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
    by_status = {s: 0 for s in REVIEW_STATUSES}
    for row in conn.execute(
        "SELECT COALESCE(NULLIF(review_status, ''), 'draft') AS st, COUNT(*) AS n "
        "FROM plate_depth_tags GROUP BY st"
    ):
        by_status[str(row["st"])] = int(row["n"])
    return {
        "total_tagged": int(total),
        "by_depth": by_depth,
        "by_quality": by_quality,
        "by_site": by_site,
        "by_status": by_status,
    }


def _img_url(rel: str | None) -> str:
    clean = str(rel or "").strip()
    return f"/api/image?file={quote(clean)}" if clean else ""


def _build_ui_html() -> str:
    template_path = WEB_DIR / "depth_tagger_ui.html"
    html = template_path.read_text(encoding="utf-8")
    depth_buttons = "\n".join(
        f'<button type="button" class="chip depth-btn" data-depth="{k}" title="Key {k}">'
        f"<span>{label}</span></button>"
        for k, label in DEPTH_LEVELS.items()
    )
    site_buttons = "\n".join(
        f'<button type="button" class="chip" data-site="{s}">{s}</button>' for s in ACT_SITES
    )
    angle_buttons = "\n".join(
        f'<button type="button" class="chip" data-angle="{a}">{a}</button>' for a in CAMERA_ANGLES
    )
    qual_buttons = "\n".join(
        f'<button type="button" class="chip" data-quality="{q}">{q}</button>'
        for q in QUALITY_TIERS
    )
    sec_buttons = "\n".join(
        f'<button type="button" class="chip" data-sec-act="{a}">{a}</button>'
        for a in SECONDARY_ACT_OPTIONS
    )
    return (
        html.replace("__DEPTH_BUTTONS__", depth_buttons)
        .replace("__SITE_BUTTONS__", site_buttons)
        .replace("__ANGLE_BUTTONS__", angle_buttons)
        .replace("__QUAL_BUTTONS__", qual_buttons)
        .replace("__SEC_ACT_BUTTONS__", sec_buttons)
    )


def _mount_optional_act_depth(
    app: web.Application,
    *,
    lib: ReferenceLibrary,
    resolved_ref: Path,
    resolved_db: Path,
) -> None:
    """Lazily mount Act-Depth Review routes if `reference_studio.act_depth` is available."""
    try:
        from .act_depth import mount_act_depth_routes
    except ImportError:
        return

    sig = inspect.signature(mount_act_depth_routes)
    params = sig.parameters
    kwargs: dict[str, Any] = {}
    if "lib" in params:
        kwargs["lib"] = lib
    if "library" in params:
        kwargs["library"] = lib
    if "ref_lib_root" in params:
        kwargs["ref_lib_root"] = resolved_ref
    if "db_path" in params:
        kwargs["db_path"] = resolved_db

    if kwargs:
        mount_act_depth_routes(app, **kwargs)
    elif len(params) >= 2:
        mount_act_depth_routes(app, lib)
    else:
        mount_act_depth_routes(app)


def create_app(
    *,
    db_path: Path | None = None,
    ref_lib_root: Path | None = None,
) -> web.Application:
    """Build the unified aiohttp application for Bulk Insertion & Depth Tagging."""
    resolved_ref = (
        Path(ref_lib_root).resolve() if ref_lib_root is not None else default_ref_lib_root()
    )
    resolved_db = (
        Path(db_path).resolve()
        if db_path is not None
        else (resolved_ref / "reference_library.db").resolve()
    )
    lib = ReferenceLibrary(ref_lib_root=resolved_ref, db_path=resolved_db)
    lib.ensure_schema()
    lib.import_legacy_corrections()

    app = web.Application()
    _mount_optional_act_depth(
        app,
        lib=lib,
        resolved_ref=resolved_ref,
        resolved_db=resolved_db,
    )
    existing_routes = {
        (route.method.upper(), route.resource.canonical)
        for route in app.router.routes()
        if route.resource is not None
    }

    routes = web.RouteTableDef()
    coverage_html_path = WEB_DIR / "profile_coverage.html"
    review_html_path = WEB_DIR / "act_depth_review.html"

    @routes.get("/")
    async def index(request: web.Request) -> web.Response:
        del request
        return web.Response(text=_build_ui_html(), content_type="text/html")

    @routes.get("/coverage")
    async def coverage_page(request: web.Request) -> web.Response:
        del request
        if not coverage_html_path.is_file():
            return web.json_response({"error": "profile_coverage.html not found"}, status=404)
        return web.Response(
            text=coverage_html_path.read_text(encoding="utf-8"),
            content_type="text/html",
        )

    @routes.get("/api/coverage")
    async def get_coverage(request: web.Request) -> web.Response:
        refresh = str(request.query.get("refresh") or "0") == "1"
        try:
            profiles = await asyncio.to_thread(lib.load_coverage, refresh=refresh)
        except ModuleNotFoundError:
            profiles = []
        return web.json_response({"profiles": profiles}, status=200)

    @routes.get("/review")
    async def review_page(request: web.Request) -> web.Response:
        del request
        if not review_html_path.is_file():
            return web.json_response({"error": "act_depth_review.html not found"}, status=404)
        return web.Response(
            text=review_html_path.read_text(encoding="utf-8"),
            content_type="text/html",
        )

    @routes.get("/api/albums")
    async def get_albums(request: web.Request) -> web.Response:
        del request
        albums = await asyncio.to_thread(lib.load_review_albums)
        return web.json_response({"albums": albums}, status=200)

    @routes.get("/api/review/plates")
    async def get_review_plates(request: web.Request) -> web.Response:
        act = str(request.query.get("act") or "").strip()
        shoot = str(request.query.get("shoot") or "").strip()
        flag = str(request.query.get("flag") or "").strip()
        try:
            offset = max(0, int(request.query.get("offset") or 0))
            limit = max(1, min(500, int(request.query.get("limit") or 24)))
        except ValueError:
            return web.json_response({"error": "Invalid limit/offset"}, status=400)
        rows = await asyncio.to_thread(lib.load_review_plates, act=act, shoot=shoot, flag=flag)
        return web.json_response(
            {"total": len(rows), "offset": offset, "plates": rows[offset : offset + limit]},
            status=200,
        )

    @routes.get("/media")
    async def get_review_media(request: web.Request) -> web.Response:
        rel = str(request.query.get("rel") or "").strip()
        if not rel:
            return web.json_response({"error": "Missing 'rel' query parameter"}, status=400)
        try:
            target = lib.resolve_media_path(rel)
        except (PathTraversalError, FileNotFoundError, ValueError) as exc:
            if isinstance(exc, FileNotFoundError):
                return web.json_response({"error": "not found"}, status=404)
            return error_response_for(exc)
        if target.suffix.lower() not in ALLOWED_IMAGE_EXTENSIONS:
            return web.json_response({"error": "Unsupported image extension"}, status=403)
        return web.FileResponse(target)

    @routes.post("/api/correction")
    async def post_review_correction(request: web.Request) -> web.Response:
        if not is_loopback_remote(getattr(request, "remote", None)):
            return web.json_response({"error": "Loopback clients only"}, status=403)
        body, err = await parse_json_object(request, allow_empty=False)
        if err is not None:
            return err
        assert body is not None
        try:
            saved = await asyncio.to_thread(lib.save_review_correction, body)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response({"saved": saved}, status=200)

    @routes.post("/api/corrections")
    async def post_review_corrections(request: web.Request) -> web.Response:
        if not is_loopback_remote(getattr(request, "remote", None)):
            return web.json_response({"error": "Loopback clients only"}, status=403)
        body, err = await parse_json_object(request, allow_empty=False)
        if err is not None:
            return err
        assert body is not None
        items = body.get("corrections")
        if not isinstance(items, list):
            return web.json_response({"error": "corrections list is required"}, status=400)
        try:
            saved = await asyncio.to_thread(lib.save_review_corrections, items)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response({"saved": saved}, status=200)

    @routes.post("/api/promote-anchor")
    async def post_promote_anchor(request: web.Request) -> web.Response:
        if not is_loopback_remote(getattr(request, "remote", None)):
            return web.json_response({"error": "Loopback clients only"}, status=403)
        body, err = await parse_json_object(request, allow_empty=False)
        if err is not None:
            return err
        assert body is not None
        plate_id = str(body.get("plate_id") or "").strip()
        source_table = str(body.get("source_table") or "shoot_plates").strip()
        try:
            res = await asyncio.to_thread(
                lib.promote_to_anchor, plate_id, source_table=source_table
            )
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response(res, status=200)

    @routes.get("/api/filters")
    async def get_filters(request: web.Request) -> web.Response:
        del request

        def _read() -> dict[str, Any]:
            with lib.connect() as conn:
                has_shoots = _table_exists(conn, "shoot_plates")
                has_catalog = _table_exists(conn, "plates")
                group_counts: dict[str, int] = {}
                if has_shoots:
                    for r in conn.execute(
                        "SELECT COALESCE(act_group, 'uncategorized') AS ag, COUNT(*) AS n "
                        "FROM shoot_plates GROUP BY ag"
                    ):
                        group_counts[str(r["ag"])] = group_counts.get(str(r["ag"]), 0) + int(r["n"])
                if has_catalog:
                    dedupe_clause = (
                        "WHERE COALESCE(p.sha256, '') = '' OR p.sha256 NOT IN "
                        "(SELECT sha256 FROM shoot_plates WHERE COALESCE(sha256, '') != '')"
                        if has_shoots
                        else ""
                    )
                    for r in conn.execute(
                        f"SELECT COALESCE(p.act_group, 'uncategorized') AS ag, COUNT(*) AS n "
                        f"FROM plates p {dedupe_clause} GROUP BY ag"
                    ):
                        group_counts[str(r["ag"])] = group_counts.get(str(r["ag"]), 0) + int(r["n"])

                act_groups = [
                    {"act_group": ag, "count": cnt}
                    for ag, cnt in sorted(group_counts.items(), key=lambda kv: (-kv[1], kv[0]))
                ]
                shoots = (
                    [
                        {"shoot_key": str(r["shoot_key"]), "count": int(r["n"])}
                        for r in conn.execute(
                            "SELECT shoot_key, COUNT(*) AS n FROM shoot_plates "
                            "GROUP BY shoot_key ORDER BY n DESC"
                        )
                    ]
                    if has_shoots
                    else []
                )
                profiles: list[dict[str, Any]] = []
                triage_stats: dict[str, int] = {}
                if _table_exists(conn, "plate_metadata_audit"):
                    for r in conn.execute(
                        """
                        SELECT resolved_profile, MAX(atlas_linked) AS atlas_linked,
                               COUNT(DISTINCT sha256) AS n
                        FROM plate_metadata_audit
                        WHERE COALESCE(resolved_profile, '') != ''
                        GROUP BY resolved_profile
                        ORDER BY n DESC
                        LIMIT 60
                        """
                    ):
                        profiles.append(
                            {
                                "profile": str(r["resolved_profile"]),
                                "atlas_linked": bool(r["atlas_linked"]),
                                "count": int(r["n"]),
                            }
                        )
                    for r in conn.execute(
                        """
                        SELECT COALESCE(NULLIF(cpu_triage_flag, ''), 'keep') AS flag,
                               COUNT(DISTINCT sha256) AS n
                        FROM plate_metadata_audit
                        GROUP BY flag
                        """
                    ):
                        triage_stats[str(r["flag"])] = int(r["n"])
                return {
                    "act_groups": act_groups,
                    "shoots": shoots,
                    "profiles": profiles,
                    "triage_stats": triage_stats,
                    "stats": _query_stats(conn),
                }

        data = await asyncio.to_thread(_read)
        return web.json_response(data, status=200)

    @routes.get("/api/plates")
    async def get_plates(request: web.Request) -> web.Response:
        act_group = str(request.query.get("act_group") or "").strip()
        shoot_key = str(request.query.get("shoot_key") or "").strip()
        profile = str(request.query.get("profile") or "").strip()
        has_depth = str(request.query.get("has_depth") or "0") == "1"
        multi_use_only = str(request.query.get("multi_use_only") or "0") == "1"
        hide_bursts = str(request.query.get("hide_bursts") or "0") == "1"
        raw_status = str(request.query.get("status_filter") or "").strip().lower()
        if not raw_status:
            is_untagged = str(request.query.get("untagged_only") or "0") == "1"
            raw_status = "untagged" if is_untagged else "all"
        source = str(request.query.get("source") or "all").strip().lower()
        try:
            limit = max(1, min(500, int(request.query.get("limit") or 200)))
            offset = max(0, int(request.query.get("offset") or 0))
        except ValueError:
            return web.json_response({"error": "Invalid limit/offset"}, status=400)

        def _append_status_clause(clauses: list[str], params: list[Any]) -> None:
            if raw_status == "untagged":
                clauses.append("t.plate_id IS NULL")
            elif raw_status in REVIEW_STATUSES:
                clauses.append("t.review_status = ?")
                params.append(raw_status)

        def _query() -> list[dict[str, Any]]:
            with lib.connect() as conn:
                has_shoots = _table_exists(conn, "shoot_plates")
                has_catalog = _table_exists(conn, "plates")
                union_parts: list[str] = []
                if source in ("all", "shoots") and has_shoots:
                    union_parts.append(
                        """
                        SELECT sp.id, 'shoot_plates' AS source_table, sp.shoot_key,
                               sp.act_group, sp.visual_act, sp.plate_file,
                               sp.pose_file, sp.depth_file, sp.sha256
                        FROM shoot_plates sp
                        """
                    )
                if source in ("all", "catalog") and has_catalog and not shoot_key:
                    dedupe = (
                        "WHERE COALESCE(p.sha256, '') = '' OR p.sha256 NOT IN "
                        "(SELECT sha256 FROM shoot_plates WHERE COALESCE(sha256, '') != '')"
                        if (source == "all" and has_shoots)
                        else ""
                    )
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
                    return []

                clauses: list[str] = []
                params: list[Any] = []
                if act_group:
                    clauses.append("u.act_group = ?")
                    params.append(act_group)
                if shoot_key:
                    clauses.append("u.shoot_key = ?")
                    params.append(shoot_key)
                if has_depth:
                    clauses.append("COALESCE(u.depth_file, '') != ''")
                if profile == "atlas_only":
                    clauses.append("COALESCE(ma.atlas_linked, 0) = 1")
                elif profile:
                    clauses.append("ma.resolved_profile = ?")
                    params.append(profile)
                if multi_use_only:
                    clauses.append("COALESCE(ma.is_multi_use, 0) = 1")
                if hide_bursts:
                    clauses.append("COALESCE(ma.cpu_triage_flag, 'keep') != 'near_dup_burst'")
                _append_status_clause(clauses, params)
                where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
                sql = f"""
                    WITH unified AS (
                        {' UNION ALL '.join(union_parts)}
                    )
                    SELECT u.id, u.source_table, u.shoot_key, u.act_group,
                           u.visual_act, u.plate_file, u.pose_file, u.depth_file,
                           u.sha256, t.act_site, t.depth_level, t.camera_angle,
                           t.quality_tier, t.notes, t.annotations_json,
                           COALESCE(t.review_status, '') AS review_status,
                           COALESCE(t.locked_export_file, '') AS locked_export_file,
                           COALESCE(t.confirmed_secondary_acts_json, '[]')
                               AS confirmed_secondary_acts_json,
                           COALESCE(ma.resolved_profile, '') AS resolved_profile,
                           COALESCE(ma.atlas_linked, 0) AS atlas_linked,
                           COALESCE(ma.atlas_slug, '') AS atlas_slug,
                           COALESCE(ma.secondary_acts_json, '[]') AS secondary_acts_json,
                           COALESCE(ma.cpu_triage_flag, 'keep') AS cpu_triage_flag,
                           ma.laplacian_var
                    FROM unified u
                    LEFT JOIN plate_depth_tags t ON t.plate_id = u.id
                    LEFT JOIN plate_metadata_audit ma ON ma.plate_id = u.id
                    {where}
                    ORDER BY COALESCE(u.depth_file, '') != '' DESC,
                             u.shoot_key, u.id
                    LIMIT ? OFFSET ?
                """
                rows_out = [dict(r) for r in conn.execute(sql, [*params, limit, offset])]
                for item in rows_out:
                    item["plate_url"] = _img_url(item.get("plate_file"))
                    item["depth_url"] = _img_url(item.get("depth_file"))
                return rows_out

        plates = await asyncio.to_thread(_query)
        return web.json_response({"count": len(plates), "plates": plates}, status=200)

    @routes.get("/api/image")
    async def get_image(request: web.Request) -> web.Response:
        rel = str(request.query.get("file") or "").strip()
        if not rel:
            return web.json_response({"error": "Missing 'file' query parameter"}, status=400)
        try:
            target, _ = validate_relative_path(rel, resolved_ref)
        except (PathTraversalError, ValueError) as exc:
            return error_response_for(exc)
        if target.suffix.lower() not in ALLOWED_IMAGE_EXTENSIONS:
            return web.json_response({"error": "Unsupported image extension"}, status=403)
        if not target.is_file():
            return web.json_response({"error": "Image file not found"}, status=404)
        return web.FileResponse(target)

    @routes.post("/api/tag")
    async def post_tag(request: web.Request) -> web.Response:
        if not is_loopback_remote(getattr(request, "remote", None)):
            return web.json_response({"error": "Loopback clients only"}, status=403)
        body, err = await parse_json_object(request, allow_empty=False)
        if err is not None:
            return err
        assert body is not None

        plate_id = str(body.get("plate_id") or "").strip()
        source_table = str(body.get("source_table") or "shoot_plates").strip()
        sha256 = str(body.get("sha256") or "").strip()
        plate_file = str(body.get("plate_file") or "").strip()
        if not plate_id or not plate_file:
            return web.json_response({"error": "Missing plate_id or plate_file"}, status=400)

        raw_depth = body.get("depth_level")
        depth_level: int | None = None
        if raw_depth is not None and raw_depth != "":
            try:
                depth_level = int(raw_depth)
            except (TypeError, ValueError):
                return web.json_response({"error": "depth_level must be 1..5"}, status=400)
            if depth_level < 1 or depth_level > 5:
                return web.json_response({"error": "depth_level must be 1..5"}, status=400)

        act_site = str(body.get("act_site") or "").strip()
        if act_site and act_site not in ACT_SITES:
            return web.json_response({"error": f"Invalid act_site {act_site!r}"}, status=400)
        camera_angle = str(body.get("camera_angle") or "").strip()
        if camera_angle and camera_angle not in CAMERA_ANGLES:
            msg = f"Invalid camera_angle {camera_angle!r}"
            return web.json_response({"error": msg}, status=400)
        quality_tier = str(body.get("quality_tier") or "").strip()
        if quality_tier and quality_tier not in QUALITY_TIERS:
            msg = f"Invalid quality_tier {quality_tier!r}"
            return web.json_response({"error": msg}, status=400)
        review_status = str(body.get("review_status") or "draft").strip().lower()
        if review_status not in REVIEW_STATUSES:
            msg = f"Invalid review_status {review_status!r}"
            return web.json_response({"error": msg}, status=400)

        act_group = str(body.get("act_group") or "").strip()
        notes = str(body.get("notes") or "").strip()
        raw_anns = body.get("annotations_json", [])
        anns_str = raw_anns if isinstance(raw_anns, str) else json.dumps(raw_anns)
        has_sec_field = "confirmed_secondary_acts_json" in body
        raw_sec = body.get("confirmed_secondary_acts_json", [])
        if isinstance(raw_sec, str):
            try:
                sec_list = json.loads(raw_sec)
            except json.JSONDecodeError:
                sec_list = []
        elif isinstance(raw_sec, list):
            sec_list = raw_sec
        else:
            sec_list = []
        clean_sec = [
            str(s).strip()
            for s in sec_list
            if str(s).strip() in SECONDARY_ACT_OPTIONS
        ]
        sec_str_payload = json.dumps(sorted(set(clean_sec)))

        stem = (sha256[:12] if sha256 else plate_id.replace(":", "_").replace("/", "_"))[:24]
        masks_dir = resolved_ref / "maps" / "depth_tags"
        saved_masks: dict[str, str] = {}

        def _save_and_upsert() -> tuple[dict[str, Any], str]:
            user_rev_root = (resolved_ref / "user_reviewed").resolve()
            now_iso = datetime.now(UTC).isoformat()
            with lib.connect() as conn:
                existing = conn.execute(
                    """
                    SELECT insertion_mask_file, shaft_mask_file, fluid_mask_file,
                           avoid_mask_file, locked_export_file,
                           confirmed_secondary_acts_json
                    FROM plate_depth_tags WHERE plate_id = ?
                    """,
                    (plate_id,),
                ).fetchone()
                sec_str = (
                    sec_str_payload
                    if has_sec_field
                    else (
                        str(existing["confirmed_secondary_acts_json"] or "[]")
                        if existing
                        else "[]"
                    )
                )

                final_masks: dict[str, str] = {}
                for key, suffix, col in (
                    ("insertion_mask_data_url", "insertion", "insertion_mask_file"),
                    ("shaft_mask_data_url", "shaft", "shaft_mask_file"),
                    ("fluid_mask_data_url", "fluid", "fluid_mask_file"),
                    ("avoid_mask_data_url", "avoid", "avoid_mask_file"),
                ):
                    old_rel = str(existing[col] or "").strip() if existing else ""
                    if key in body:
                        payload = str(body.get(key) or "").strip()
                        if payload:
                            png_bytes = _decode_mask_png(payload)
                            if png_bytes is None:
                                raise ValueError(f"Invalid PNG data URL for {key}")
                            rel_mask = f"maps/depth_tags/{stem}_{suffix}.png"
                            _atomic_write_bytes(masks_dir / f"{stem}_{suffix}.png", png_bytes)
                            saved_masks[suffix] = rel_mask
                            final_masks[suffix] = rel_mask
                        else:
                            # Explicitly cleared in UI -> remove stale mask file and DB value
                            final_masks[suffix] = ""
                            if old_rel:
                                try:
                                    stale_p, _ = validate_relative_path(old_rel, resolved_ref)
                                    stale_p.unlink(missing_ok=True)
                                except (PathTraversalError, OSError):
                                    pass
                            (masks_dir / f"{stem}_{suffix}.png").unlink(missing_ok=True)
                    else:
                        final_masks[suffix] = old_rel

                old_locked = (
                    str(existing["locked_export_file"] or "").strip() if existing else ""
                )
                if review_status == "locked":
                    locked_export_file = _materialize_user_reviewed_link(
                        resolved_ref,
                        plate_file,
                        act_site,
                        act_group,
                        quality_tier,
                        stem,
                    )
                else:
                    locked_export_file = ""

                if old_locked and old_locked != locked_export_file:
                    try:
                        stale_link, _ = validate_relative_path(old_locked, resolved_ref)
                        if user_rev_root in stale_link.parents:
                            stale_link.unlink(missing_ok=True)
                    except (PathTraversalError, OSError):
                        pass

                confidence_tier = (
                    "locked_human" if review_status == "locked" else "verified_cpu"
                )
                conn.execute(
                    """
                    INSERT INTO plate_depth_tags (
                        plate_id, source_table, sha256, plate_file, act_group,
                        act_site, depth_level, camera_angle, quality_tier, notes,
                        annotations_json, insertion_mask_file, shaft_mask_file,
                        fluid_mask_file, avoid_mask_file, review_status,
                        locked_export_file, confirmed_secondary_acts_json,
                        written_by, source_evidence, confidence_tier, supersedes_id,
                        updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(plate_id) DO UPDATE SET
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
                        written_by = excluded.written_by,
                        source_evidence = excluded.source_evidence,
                        confidence_tier = excluded.confidence_tier,
                        supersedes_id = excluded.supersedes_id,
                        updated_at = excluded.updated_at
                    """,
                    (
                        plate_id,
                        source_table,
                        sha256,
                        plate_file,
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
                        "human_tagger",
                        plate_id,
                        confidence_tier,
                        plate_id,
                        now_iso,
                    ),
                )
                conn.commit()
                return _query_stats(conn), locked_export_file

        try:
            stats, locked_file = await asyncio.to_thread(_save_and_upsert)
        except (ValueError, PathTraversalError, FileNotFoundError) as exc:
            return web.json_response({"error": str(exc)}, status=400)

        return web.json_response(
            {
                "ok": True,
                "plate_id": plate_id,
                "review_status": review_status,
                "locked_export_file": locked_file,
                "saved_masks": saved_masks,
                "stats": stats,
            },
            status=200,
        )

    @routes.get("/api/export")
    async def export_tags(request: web.Request) -> web.Response:
        del request
        records = await asyncio.to_thread(lib.export_reviews_jsonl)
        return web.json_response({"count": len(records), "records": records}, status=200)

    filtered_routes = [
        route
        for route in routes
        if isinstance(route, web.RouteDef)
        and (route.method.upper(), route.path) not in existing_routes
    ]
    app.router.add_routes(filtered_routes)
    return app


def cli_main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `ref-studio serve`."""
    parser = argparse.ArgumentParser(
        prog="ref-studio serve",
        description="Run the unified :8199 Depth Tagger + Act-Depth Review server.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8199, help="Bind port (default: 8199)")
    parser.add_argument(
        "--root",
        "--ref-lib",
        dest="root",
        type=Path,
        default=default_ref_lib_root(),
        help="Reference library root directory",
    )
    parser.add_argument("--db", type=Path, default=None, help="Override reference_library.db path")
    args = parser.parse_args(argv)

    app = create_app(db_path=args.db, ref_lib_root=args.root)
    print(f"[OK] Chromatic Reference Studio listening at http://{args.host}:{args.port}")
    web.run_app(app, host=args.host, port=args.port, print=None)
    return 0


main = cli_main


if __name__ == "__main__":
    raise SystemExit(cli_main())
