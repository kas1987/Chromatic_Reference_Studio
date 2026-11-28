"""Shared aiohttp JSON, image-serving, and route-binding helpers."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from .path_guard import PathTraversalError, ensure_json_dict

ALLOWED_IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
)


def parse_non_negative_int(raw: str | None, *, name: str) -> int | None:
    """Parse an optional non-negative integer query parameter."""
    if raw is None or raw == "":
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"Query parameter {name!r} must be an integer") from exc
    if value < 0:
        raise ValueError(f"Query parameter {name!r} must be >= 0")
    return value


async def parse_json_object(
    request: Any,
    *,
    allow_empty: bool = False,
) -> tuple[dict[str, Any] | None, Any | None]:
    """Parse an aiohttp JSON request body into a dict, or return (None, 400 response)."""
    from aiohttp import web

    if allow_empty:
        raw_text = await request.text()
        if not raw_text.strip():
            return {}, None
        try:
            raw_json = json.loads(raw_text)
        except json.JSONDecodeError:
            return None, web.json_response({"error": "Invalid JSON body."}, status=400)
        if not isinstance(raw_json, dict):
            return None, web.json_response(
                {"error": "Request body must be a JSON object."}, status=400
            )
        return raw_json, None

    try:
        raw_json = await request.json()
    except (json.JSONDecodeError, ValueError, Exception):
        return None, web.json_response({"error": "Invalid JSON body."}, status=400)

    body = ensure_json_dict(raw_json)
    if not body:
        return None, web.json_response(
            {"error": "Request body must be a JSON object."}, status=400
        )
    return body, None


def error_response_for(
    exc: Exception,
    *,
    not_found_msg: str = "Not found.",
    forbidden_msg: str = "Forbidden: path traversal rejected.",
) -> Any:
    """Translate domain exceptions into aiohttp JSON responses safely."""
    from aiohttp import web

    if isinstance(exc, PathTraversalError):
        return web.json_response({"error": forbidden_msg}, status=403)
    if isinstance(exc, PermissionError):
        return web.json_response({"error": str(exc)}, status=403)
    if isinstance(exc, FileNotFoundError):
        return web.json_response({"error": not_found_msg}, status=404)
    if isinstance(exc, ValueError):
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response({"error": str(exc)}, status=500)


def already_registered(target: Any, method: str, path: str) -> bool:
    """Return True if a route matching method and path is already registered on target."""
    method_u = method.upper()
    try:
        for route in target:
            if getattr(route, "path", None) != path:
                continue
            route_method = getattr(route, "method", None)
            if route_method is None or str(route_method).upper() == method_u:
                return True
    except TypeError:
        pass
    return False


def bind_route(
    target: Any,
    method: str,
    path: str,
    handler: Callable[[Any], Awaitable[Any]],
) -> None:
    """Bind an aiohttp or RouteTableDef route idempotently."""
    method_l = method.lower()
    add_name = f"add_{method_l}"
    if hasattr(target, "router") and hasattr(target.router, add_name):
        getattr(target.router, add_name)(path, handler)
    elif hasattr(target, add_name):
        getattr(target, add_name)(path, handler)
    elif hasattr(target, method_l):
        if not already_registered(target, method, path):
            getattr(target, method_l)(path)(handler)
    else:
        raise TypeError(f"Unsupported route target type: {type(target).__name__}")


async def serve_image_response(
    request: Any,
    *,
    resolve_fn: Callable[[str], Path | None],
    not_found_msg: str = "Image not found.",
    unsupported_msg: str = "Forbidden: unsupported image file type.",
) -> Any:
    """Serve a validated image file from a ?file= or ?path= query parameter."""
    from aiohttp import web

    file_param = request.query.get("file") or request.query.get("path") or ""
    if not file_param.strip():
        return web.json_response({"error": "Missing 'file' query parameter."}, status=400)

    try:
        resolved = resolve_fn(file_param)
    except (PathTraversalError, PermissionError, FileNotFoundError, ValueError) as exc:
        return error_response_for(
            exc,
            not_found_msg=not_found_msg,
            forbidden_msg="Forbidden: path traversal rejected.",
        )

    if resolved is None:
        return web.json_response({"error": not_found_msg}, status=404)

    if resolved.suffix.lower() not in ALLOWED_IMAGE_EXTENSIONS:
        return web.json_response({"error": unsupported_msg}, status=403)

    if not resolved.is_file():
        return web.json_response({"error": not_found_msg}, status=404)

    return web.FileResponse(resolved)
