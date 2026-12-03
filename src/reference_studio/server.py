"""Unified :8199 Reference Studio server (Depth Tagger + Act-Depth Review)."""

from __future__ import annotations

import argparse
import asyncio
import base64
import inspect
import io
import json
import os
import re
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from aiohttp import web
from PIL import Image

from .acts import CANONICAL_ACTS
from .library import DepthTaggerFacets, PlatePage, ReferenceLibrary, default_ref_lib_root
from .path_guard import (
    PathTraversalError,
    is_loopback_remote,
    normalize_relative_posix,
    validate_relative_path,
)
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
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".tmp_{dest.stem}_", suffix=".png")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        os.replace(tmp_path, dest)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _relocate_locked_catalog_plate(
    resolved_ref: Path,
    plate_file: str,
    act_group: str,
) -> str:
    """Move a locked Human Act plate into ``catalog/acts/<act_group>/`` keeping the same stem."""
    clean_act = str(act_group or "").strip()
    if clean_act not in CANONICAL_ACTS:
        return plate_file
    src_path, _ = validate_relative_path(plate_file, resolved_ref)
    if not src_path.is_file():
        raise FileNotFoundError(f"Source plate not found: {plate_file}")
    stem = src_path.name
    target_rel = f"catalog/acts/{clean_act}/{stem}"
    dest_path, _ = validate_relative_path(target_rel, resolved_ref)
    try:
        if dest_path.resolve() == src_path.resolve():
            return target_rel.replace("\\", "/")
    except OSError:
        pass
    if dest_path.exists():
        try:
            same = os.path.samefile(src_path, dest_path)
        except OSError as exc:
            raise FileExistsError(f"Cannot move {plate_file} onto {target_rel}: {exc}") from exc
        if not same:
            raise FileExistsError(f"Refusing to replace a different plate at {target_rel}")
        if dest_path.resolve() != src_path.resolve():
            src_path.unlink(missing_ok=True)
        return target_rel.replace("\\", "/")
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src_path), str(dest_path))
    return target_rel.replace("\\", "/")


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

        plate_id = str(body.get("plate_id") or "").strip()
        source_table = str(body.get("source_table") or "shoot_plates").strip()
        sha256 = str(body.get("sha256") or "").strip()
        plate_file = normalize_relative_posix(str(body.get("plate_file") or "").strip())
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
        clean_sec = [str(s).strip() for s in sec_list if str(s).strip() in SECONDARY_ACT_OPTIONS]
        sec_str_payload = json.dumps(sorted(set(clean_sec)))

        raw_stem = sha256[:12] if sha256 else plate_id
        stem = re.sub(r"[^A-Za-z0-9_-]+", "_", raw_stem).strip("._-")[:24] or "plate"
        masks_dir = (resolved_ref / "maps" / "depth_tags").resolve()
        saved_masks: dict[str, str] = {}

        def _save_and_upsert() -> tuple[str, str]:
            now_iso = datetime.now(UTC).isoformat()
            with lib.connect() as conn:
                existing = conn.execute(
                    """
                    SELECT plate_id, insertion_mask_file, shaft_mask_file, fluid_mask_file,
                           avoid_mask_file, locked_export_file,
                           confirmed_secondary_acts_json
                    FROM plate_depth_tags
                    WHERE plate_id = ?
                       OR (COALESCE(plate_file, '') != '' AND plate_file = ?)
                    ORDER BY (plate_id = ?) DESC, updated_at DESC
                    LIMIT 1
                    """,
                    (plate_id, plate_file, plate_id),
                ).fetchone()
                target_plate_id = str(existing["plate_id"]) if existing else plate_id
                sec_str = (
                    sec_str_payload
                    if has_sec_field
                    else (
                        str(existing["confirmed_secondary_acts_json"] or "[]") if existing else "[]"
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
                    mask_target, _ = validate_relative_path(f"{stem}_{suffix}.png", masks_dir)
                    if key in body:
                        payload = str(body.get(key) or "").strip()
                        if payload:
                            png_bytes = _decode_mask_png(payload)
                            if png_bytes is None:
                                raise ValueError(f"Invalid PNG data URL for {key}")
                            rel_mask = f"maps/depth_tags/{stem}_{suffix}.png"
                            _atomic_write_bytes(mask_target, png_bytes)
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
                            mask_target.unlink(missing_ok=True)
                    else:
                        final_masks[suffix] = old_rel

                old_locked = str(existing["locked_export_file"] or "").strip() if existing else ""
                effective_plate_file = plate_file
                if review_status == "locked" and act_group in CANONICAL_ACTS:
                    effective_plate_file = _relocate_locked_catalog_plate(
                        resolved_ref,
                        plate_file,
                        act_group,
                    )
                if review_status == "locked":
                    locked_export_file = old_locked
                else:
                    locked_export_file = ""

                confidence_tier = "locked_human" if review_status == "locked" else "verified_cpu"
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
                        "human_tagger",
                        plate_id,
                        confidence_tier,
                        plate_id,
                        now_iso,
                    ),
                )
                if (
                    review_status == "locked"
                    and act_group in CANONICAL_ACTS
                    and effective_plate_file != plate_file
                ):
                    for table in (source_table, "plates", "shoot_plates", "plate_metadata_audit"):
                        if conn.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                            (table,),
                        ).fetchone():
                            id_col = "plate_id" if table == "plate_metadata_audit" else "id"
                            cols = {
                                str(r[1])
                                for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
                            }
                            if "plate_file" in cols:
                                conn.execute(
                                    f"UPDATE {table} SET plate_file = ? "
                                    f"WHERE {id_col} = ? OR plate_file = ?",
                                    (effective_plate_file, plate_id, plate_file),
                                )
                conn.commit()
                return locked_export_file, effective_plate_file

        try:
            locked_file, effective_plate = await asyncio.to_thread(_save_and_upsert)
        except (ValueError, PathTraversalError, FileNotFoundError, FileExistsError) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        stats = await asyncio.to_thread(lib.depth_tag_stats)

        return web.json_response(
            {
                "ok": True,
                "plate_id": plate_id,
                "review_status": review_status,
                "locked_export_file": locked_file,
                "saved_masks": saved_masks,
                "stats": stats.as_dict(),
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
