"""Unified :8199 Reference Studio server (Depth Tagger + Act-Depth Review)."""

from __future__ import annotations

import argparse
import asyncio
import inspect
import math
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import quote

from aiohttp import web

from .acts import CANONICAL_ACTS
from .library import (
    ACT_SITES,
    ACTION_TAGS,
    CAMERA_ANGLES,
    CAST_TIERS,
    QUALITY_TIERS,
    DepthTaggerFacets,
    PlatePage,
    ReferenceLibrary,
    default_ref_lib_root,
)
from .path_guard import (
    PathTraversalError,
    is_loopback_remote,
    safe_output_path,
    validate_relative_path,
)
from .route_helpers import ALLOWED_IMAGE_EXTENSIONS, error_response_for, parse_json_object
from .spatial_vault import DEFAULT_VAULT_SUBDIR, SpatialVaultDB

WEB_DIR = Path(__file__).resolve().parent / "web"

DEPTH_LEVELS: dict[int, str] = {
    1: "1 · All out / no penetration",
    2: "2 · Tip / start of insertion",
    3: "3 · Head in / 1/4–1/2 depth",
    4: "4 · 3/4 to full insertion",
    5: "5 · Full insertion / hilt maxed",
}

SECONDARY_ACT_OPTIONS: tuple[str, ...] = CANONICAL_ACTS


def ensure_depth_tags_schema(db_path: Path) -> None:
    """Create or migrate plate_depth_tags, plate_metadata_audit, and archive tables."""
    ReferenceLibrary(db_path=db_path).ensure_schema()


def _img_url(rel: str | None) -> str:
    clean = str(rel or "").strip()
    return f"/api/image?file={quote(clean)}" if clean else ""


def _filters_payload(facets: DepthTaggerFacets) -> dict[str, Any]:
    return {
        "act_groups": [
            {"act_group": row.act_group, "count": row.count} for row in facets.act_groups
        ],
        "shoots": [
            {
                "shoot_key": row.shoot_key,
                "count": row.count,
                "tagged_count": row.tagged_count,
                "locked_count": row.locked_count,
                "profile": row.profile,
                "cover_url": _img_url(row.cover),
            }
            for row in facets.shoots
        ],
        "profiles": [
            {"profile": row.profile, "atlas_linked": row.atlas_linked, "count": row.count}
            for row in facets.profiles
        ],
        "triage_stats": dict(facets.triage_stats),
        "stats": facets.stats.as_dict(),
    }


def _build_ui_html() -> str:
    template_path = WEB_DIR / "depth_tagger_ui.html"
    html = template_path.read_text(encoding="utf-8")
    site_short = {
        "vaginal_single": "Vaginal",
        "anal_single": "Anal",
        "oral_single": "Oral",
        "multi_site": "Multi",
        "non_penetrative": "None",
    }
    angle_short = {
        "pov": "POV",
        "doggy_rear": "Rear",
        "side_profile": "Side",
        "front_missionary": "Front",
        "cowgirl_top": "Top",
        "closeup_macro": "Macro",
    }
    quality_short = {
        "gold_reference": "Gold",
        "studio_ok": "OK",
        "lived_in_accurate": "Lived-in",
        "occluded_skip": "Skip",
        "reject_bad": "Reject",
    }
    depth_buttons = "\n".join(
        f'<button type="button" class="chip depth-btn" data-depth="{k}" title="{label}">'
        f"<span>{k}</span></button>"
        for k, label in DEPTH_LEVELS.items()
    )
    site_buttons = "\n".join(
        f'<button type="button" class="chip" data-site="{s}" title="{s}">'
        f"{site_short.get(s, s)}</button>"
        for s in ACT_SITES
    )
    angle_buttons = "\n".join(
        f'<button type="button" class="chip" data-angle="{a}" title="{a}">'
        f"{angle_short.get(a, a)}</button>"
        for a in CAMERA_ANGLES
    )
    qual_buttons = "\n".join(
        f'<button type="button" class="chip" data-quality="{q}" title="{q}">'
        f"{quality_short.get(q, q)}</button>"
        for q in QUALITY_TIERS
    )
    sec_buttons = "\n".join(
        f'<button type="button" class="chip" data-sec-act="{a}">{a}</button>'
        for a in SECONDARY_ACT_OPTIONS
    )
    human_act_buttons = "\n".join(
        f'<button type="button" class="chip" data-human-act="{a}" title="{a}">{a}</button>'
        for a in CANONICAL_ACTS
    )
    fluid_buttons = "\n".join(
        f'<button type="button" class="chip" data-fluid="{v}" title="{v}">{v}</button>'
        for v in ("none", "visible", "subject")
    )
    disposition_buttons = "\n".join(
        f'<button type="button" class="chip" data-disposition="{v}" title="{v}">{v}</button>'
        for v in ("", "reject", "archive")
        if v
    )
    disposition_buttons = (
        '<button type="button" class="chip" data-disposition="" title="clear">clear</button>\n'
        + disposition_buttons
    )
    insertion_site_buttons = "\n".join(
        f'<button type="button" class="chip" data-insertion-site="{v}" title="{v}">{v}</button>'
        for v in ("vaginal", "anal")
    )
    cast_buttons = "\n".join(
        f'<button type="button" class="chip" data-cast="{v}" title="{label}">{label}</button>'
        for v, label in (
            ("couple", "couple 2"),
            ("small", "small 3–4"),
            ("gang", "gang 5–9"),
            ("crowd", "crowd 10+"),
        )
    )
    fluid_source_buttons = "\n".join(
        f'<button type="button" class="chip" data-fluid-sources="{v}" title="{v}">{v}</button>'
        for v in ("single", "multi", "extreme")
    )
    fluid_amount_buttons = "\n".join(
        f'<button type="button" class="chip" data-fluid-amount="{v}" title="{v}">{v}</button>'
        for v in ("normal", "excess")
    )

    def facet_chips(field: str, options: frozenset[str]) -> str:
        return "\n".join(
            f'<button type="button" class="chip" data-facet="{field}" '
            f'data-value="{tag}">{tag}</button>'
            for tag in sorted(options)
        )

    return (
        html.replace("__DEPTH_BUTTONS__", depth_buttons)
        .replace("__SITE_BUTTONS__", site_buttons)
        .replace("__ANGLE_BUTTONS__", angle_buttons)
        .replace("__QUAL_BUTTONS__", qual_buttons)
        .replace("__SEC_ACT_BUTTONS__", sec_buttons)
        .replace("__HUMAN_ACT_BUTTONS__", human_act_buttons)
        .replace("__FLUID_BUTTONS__", fluid_buttons)
        .replace("__DISPOSITION_BUTTONS__", disposition_buttons)
        .replace("__INSERTION_SITE_BUTTONS__", insertion_site_buttons)
        .replace("__CAST_BUTTONS__", cast_buttons)
        .replace("__CAST_TIERS__", facet_chips("cast_tier", CAST_TIERS))
        .replace("__ACTION_TAGS__", facet_chips("actions", ACTION_TAGS))
        .replace("__FLUID_SOURCE_BUTTONS__", fluid_source_buttons)
        .replace("__FLUID_AMOUNT_BUTTONS__", fluid_amount_buttons)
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
        facets = await asyncio.to_thread(lib.depth_tagger_filters)
        return web.json_response(_filters_payload(facets), status=200)

    @routes.get("/api/plates")
    async def get_plates(request: web.Request) -> web.Response:
        try:
            page = PlatePage.from_query(request.query)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        try:
            result = await asyncio.to_thread(lib.depth_tagger_plates, page)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        plates: list[dict[str, Any]] = []
        for row in result.plates:
            item = row.as_dict()
            item["plate_url"] = _img_url(item.get("plate_file"))
            item["depth_url"] = _img_url(item.get("depth_file"))
            plates.append(item)
        return web.json_response({"count": result.count, "plates": plates}, status=200)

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
        try:
            result = await asyncio.to_thread(lib.commit_depth_tag, body)
        except (ValueError, PathTraversalError, FileNotFoundError, FileExistsError) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except sqlite3.Error as exc:
            return web.json_response({"error": str(exc)}, status=409)
        except OSError as exc:
            return web.json_response({"error": str(exc)}, status=409)
        return web.json_response(result, status=200)

    @routes.get("/api/export")
    async def export_tags(request: web.Request) -> web.Response:
        del request
        records = await asyncio.to_thread(lib.export_reviews_jsonl)
        return web.json_response({"count": len(records), "records": records}, status=200)

    spatial_vault_root = safe_output_path(resolved_ref, DEFAULT_VAULT_SUBDIR)
    spatial_db = SpatialVaultDB(spatial_vault_root)

    def _spatial_media_url(rel_path: str | None) -> str:
        clean = str(rel_path or "").strip().replace("\\", "/")
        return f"/api/spatial/media?file={quote(clean)}" if clean else ""

    def _parse_opt_float(raw: str | None, name: str) -> float | None:
        text = str(raw or "").strip()
        if not text:
            return None
        try:
            value = float(text)
            if not math.isfinite(value) or ("focal" in name and value <= 0):
                raise ValueError
            return value
        except ValueError as exc:
            raise ValueError(f"Invalid float for '{name}': {text!r}") from exc

    @routes.get("/api/spatial/summary")
    async def get_spatial_summary(request: web.Request) -> web.Response:
        del request
        if not spatial_db.db_path.is_file():
            return web.json_response(
                {
                    "available": False,
                    "db_path": str(spatial_db.db_path),
                    "facets": {
                        "quadrants": [],
                        "interaction_buckets": [],
                        "pose_tags": [],
                        "presets": [],
                    },
                },
                status=200,
            )
        summary = await asyncio.to_thread(spatial_db.summary)
        facets = await asyncio.to_thread(spatial_db.available_facets)
        return web.json_response({"available": True, **summary, "facets": facets}, status=200)

    @routes.get("/api/spatial/passes")
    async def get_spatial_passes(request: web.Request) -> web.Response:
        if not spatial_db.db_path.is_file():
            return web.json_response({"available": False, "count": 0, "passes": []}, status=200)
        q = request.query
        try:
            max_focal = _parse_opt_float(q.get("max_focal_mm"), "max_focal_mm")
            max_pitch = _parse_opt_float(q.get("max_pitch_deg"), "max_pitch_deg")
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        verified_raw = str(q.get("verified_only", "1")).strip().lower()
        verified_only = verified_raw not in ("0", "false", "no")
        rows = await asyncio.to_thread(
            spatial_db.query_passes,
            quadrant_fit=(q.get("quadrant_fit") or "").strip() or None,
            interaction_bucket=(q.get("interaction_bucket") or "").strip() or None,
            pose_tag=(q.get("pose_tag") or "").strip() or None,
            preset_id=(q.get("preset_id") or "").strip() or None,
            max_focal_mm=max_focal,
            max_pitch_deg=max_pitch,
            verified_only=verified_only,
        )
        for item in rows:
            item["depth_url"] = _spatial_media_url(item.get("depth_16bit_rel_path"))
            item["normal_url"] = _spatial_media_url(item.get("normal_map_rel_path"))
        return web.json_response(
            {"available": True, "count": len(rows), "passes": rows}, status=200
        )

    @routes.get("/api/spatial/resolve")
    async def resolve_spatial_pass(request: web.Request) -> web.Response:
        if not spatial_db.db_path.is_file():
            return web.json_response(
                {"available": False, "matched": False, "pass": None}, status=200
            )
        q = request.query
        try:
            focal = _parse_opt_float(q.get("focal_mm"), "focal_mm")
            pitch = _parse_opt_float(
                q.get("camera_pitch_deg") or q.get("pitch_deg"), "pitch_deg"
            )
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        hit = await asyncio.to_thread(
            spatial_db.resolve_best_pass,
            quadrant_fit=(q.get("quadrant_fit") or "").strip() or None,
            interaction_bucket=(q.get("interaction_bucket") or "").strip() or None,
            pose_tag=(q.get("pose_tag") or "").strip() or None,
            preset_id=(q.get("preset_id") or "").strip() or None,
            focal_mm=focal,
            camera_pitch_deg=pitch,
        )
        if hit is not None:
            hit["depth_url"] = _spatial_media_url(hit.get("depth_16bit_rel_path"))
            hit["normal_url"] = _spatial_media_url(hit.get("normal_map_rel_path"))
        return web.json_response(
            {"available": True, "matched": hit is not None, "pass": hit}, status=200
        )

    @routes.get("/api/spatial/media")
    async def get_spatial_media(request: web.Request) -> web.Response:
        rel = str(request.query.get("file") or "").strip()
        if not rel:
            return web.json_response({"error": "Missing 'file' query parameter"}, status=400)
        try:
            target = safe_output_path(spatial_vault_root, rel)
            if target.relative_to(spatial_vault_root).parts[:2] not in {
                ("maps", "depth"), ("maps", "normal"), ("maps", "pose")
            }:
                raise PathTraversalError("Spatial media must be a rendered map")
        except (PathTraversalError, ValueError) as exc:
            return error_response_for(exc)
        if target.suffix.lower() not in ALLOWED_IMAGE_EXTENSIONS:
            return web.json_response({"error": "Unsupported image extension"}, status=403)
        if not target.is_file():
            return web.json_response({"error": "Spatial media file not found"}, status=404)
        return web.FileResponse(target)

    @routes.get("/api/spatial/sequences")
    async def get_spatial_sequences(request: web.Request) -> web.Response:
        if not spatial_db.db_path.is_file():
            return web.json_response({"available": False, "count": 0, "sequences": []}, status=200)
        q = request.query
        seqs = await asyncio.to_thread(
            spatial_db.query_sequences_4d,
            seq_id=(q.get("seq_id") or "").strip() or None,
            motion_phase=(q.get("motion_phase") or "").strip() or None,
        )
        return web.json_response(
            {"available": True, "count": len(seqs), "sequences": seqs}, status=200
        )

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
