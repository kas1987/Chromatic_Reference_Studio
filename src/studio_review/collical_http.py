"""Opt-in loopback shadow read service; does not switch existing readers."""

from __future__ import annotations

import argparse
import json
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from studio_review.collical_reads import (
    DEFAULT_STALE_AFTER_SECONDS,
    FILTERS,
    CursorExpired,
    ReadIndex,
)
from studio_review.collical_ui import UI_CSS, UI_HTML, UI_JS

_UNAVAILABLE_COLLECTOR = {
    "status": "unavailable",
    "available": False,
    "fresh": False,
    "empty_state": "unavailable",
    "reason": "index_unavailable",
}

_UI_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "connect-src 'self'; img-src 'none'; base-uri 'none'; "
    "frame-ancestors 'none'; form-action 'none'"
)


class ShadowReadServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        index: Path,
        *,
        enable_browser_ui: bool = False,
        stale_after_seconds: float | None = DEFAULT_STALE_AFTER_SECONDS,
    ):
        if address[0] != "127.0.0.1":
            raise ValueError("loopback required")
        self.index = ReadIndex(index, stale_after_seconds=stale_after_seconds)
        self.enable_browser_ui = bool(enable_browser_ui)
        super().__init__(address, ShadowReadHandler)


class ShadowReadHandler(BaseHTTPRequestHandler):
    server: ShadowReadServer

    def log_message(self, format, *args):
        pass

    def _send(
        self,
        status: int,
        payload: bytes,
        content_type: str,
        *,
        ui_headers: bool = False,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if ui_headers:
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", _UI_CSP)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if (
            self.client_address[0] != "127.0.0.1"
            or self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}"
        ):
            self._send(403, b'{"error":"loopback_required"}', "application/json")
            return
        url = urlsplit(self.path)
        try:
            query = parse_qs(url.query, keep_blank_values=True)
            if any(len(v) != 1 for v in query.values()):
                raise ValueError("duplicate query parameter")
            query = {k: v[0] for k, v in query.items()}
            if url.path == "/collical/ui" and self.server.enable_browser_ui:
                if query:
                    raise ValueError("unknown query parameter")
                self._send(
                    200,
                    UI_HTML.encode("utf-8"),
                    "text/html; charset=utf-8",
                    ui_headers=True,
                )
                return
            if url.path == "/collical/ui/styles.css" and self.server.enable_browser_ui:
                if query:
                    raise ValueError("unknown query parameter")
                self._send(
                    200,
                    UI_CSS.encode("utf-8"),
                    "text/css; charset=utf-8",
                    ui_headers=True,
                )
                return
            if url.path == "/collical/ui/app.js" and self.server.enable_browser_ui:
                if query:
                    raise ValueError("unknown query parameter")
                self._send(
                    200,
                    UI_JS.encode("utf-8"),
                    "text/javascript; charset=utf-8",
                    ui_headers=True,
                )
                return
            if url.path == "/collical/health":
                if query:
                    raise ValueError("unknown query parameter")
                result = self.server.index.health()
                self._send(200, json.dumps(result).encode(), "application/json")
                return
            if url.path == "/collical/events":
                if set(query) - set(FILTERS) - {"cursor", "limit"}:
                    raise ValueError("unknown query parameter")
                result = self.server.index.page(
                    {k: query[k] for k in FILTERS if k in query},
                    query.get("cursor"),
                    int(query.get("limit", "100")),
                )
                self._send(200, json.dumps(result).encode(), "application/json")
                return
            if url.path == "/collical/events/stream":
                if set(query) - {"cursor"}:
                    raise ValueError("unknown query parameter")
                cursor = self.headers.get("Last-Event-ID") or query.get("cursor")
                if not cursor:
                    raise ValueError("stream cursor required")
                rows = self.server.index.stream_batch(cursor)
                chunks = ["retry: 250\n"]
                for event_cursor, event in rows:
                    if event is None:
                        chunks.append("id: " + event_cursor + "\n\n")
                        continue
                    chunks.append(
                        "id: "
                        + event_cursor
                        + "\ndata: "
                        + json.dumps(event, separators=(",", ":"))
                        + "\n\n"
                    )
                chunks.append(": reconnect\n\n")
                self._send(
                    200, "".join(chunks).encode(), "text/event-stream; charset=utf-8"
                )
                return
            self._send(404, b'{"error":"not_found"}', "application/json")
        except CursorExpired:
            self._send(
                410,
                b'{"error":"cursor_expired","recovery":"start_new_snapshot"}',
                "application/json",
            )
        except (ValueError, TypeError):
            self._send(400, b'{"error":"invalid_request"}', "application/json")
        except (sqlite3.Error, OSError):
            self._send(
                503,
                json.dumps(
                    {
                        "error": "index_unavailable",
                        "collector": _UNAVAILABLE_COLLECTOR,
                    }
                ).encode(),
                "application/json",
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--enable-browser-ui", action="store_true")
    parser.add_argument(
        "--stale-after-seconds", type=float, default=DEFAULT_STALE_AFTER_SECONDS
    )
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("invalid port")
    server = ShadowReadServer(
        ("127.0.0.1", args.port),
        args.index,
        enable_browser_ui=args.enable_browser_ui,
        stale_after_seconds=args.stale_after_seconds,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
