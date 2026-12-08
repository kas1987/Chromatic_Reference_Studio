"""Read-only, generation-bound pages and stream positions for shadow events."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

FILTERS = ("producer", "stage", "run_id", "slug", "cell_key")
DEFAULT_STALE_AFTER_SECONDS = 300.0


class CursorExpired(ValueError):
    """The client must discard its cursor and request a new snapshot."""


def _encode(state: dict, key: str) -> str:
    raw = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
    sig = hmac.new(bytes.fromhex(key), raw, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(sig + raw).rstrip(b"=").decode()


def _decode(token: str, generation: str, key: str, mode: str) -> dict:
    try:
        if len(token) > 4096:
            raise ValueError("oversized cursor")
        packed = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        sig, raw = packed[:32], packed[32:]
        if not hmac.compare_digest(
            sig, hmac.new(bytes.fromhex(key), raw, hashlib.sha256).digest()
        ):
            raise ValueError("invalid signature")
        state = json.loads(raw)
        if state["generation"] != generation or state["mode"] != mode:
            raise ValueError("cursor generation or mode changed")
        if type(state["position"]) is not int or state["position"] < 0:
            raise ValueError("invalid position")
        if not isinstance(state["filters"], dict) or any(
            k not in FILTERS or not isinstance(v, str) or not v
            for k, v in state["filters"].items()
        ):
            raise ValueError("invalid filters")
        return state
    except (ValueError, KeyError, TypeError, UnicodeError, json.JSONDecodeError) as exc:
        raise CursorExpired("cursor_expired: start a new snapshot") from exc


class ReadIndex:
    def __init__(
        self,
        path: Path,
        *,
        stale_after_seconds: float | None = DEFAULT_STALE_AFTER_SECONDS,
    ):
        if stale_after_seconds is not None and stale_after_seconds < 0:
            raise ValueError("stale_after_seconds must be non-negative")
        self.path = path
        self.stale_after_seconds = stale_after_seconds

    def _open(self):
        con = sqlite3.connect(
            self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2
        )
        try:
            con.execute("BEGIN")
            if con.execute("SELECT kind FROM owner").fetchall() != [
                ("collical-shadow-index",)
            ]:
                raise ValueError("not a shadow index")
            generation, key = con.execute(
                "SELECT generation,cursor_key FROM read_generation"
            ).fetchone()
            return con, generation, key
        except BaseException:
            con.close()
            raise

    def _collector_state(
        self,
        con: sqlite3.Connection,
        *,
        page_event_count: int | None = None,
        now: datetime | None = None,
    ) -> dict:
        has_table = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collector_health'"
        ).fetchone()
        if not has_table:
            return {
                "status": "unavailable",
                "available": False,
                "fresh": False,
                "empty_state": "unavailable",
                "reason": "collector_health_missing",
                "last_sync_utc": None,
                "high_water_seq": 0,
                "committed_events": 0,
                "source_revisions": [],
            }
        row = con.execute(
            "SELECT status, available, reason, last_sync_utc, "
            "high_water_seq, committed_events, source_revisions_json "
            "FROM collector_health WHERE id=1"
        ).fetchone()
        if row is None:
            return {
                "status": "unavailable",
                "available": False,
                "fresh": False,
                "empty_state": "unavailable",
                "reason": "collector_health_missing",
                "last_sync_utc": None,
                "high_water_seq": 0,
                "committed_events": 0,
                "source_revisions": [],
            }
        (
            db_status,
            db_available,
            db_reason,
            last_sync_utc,
            high_water_seq,
            committed_events,
            revisions_json,
        ) = row
        try:
            revisions = json.loads(revisions_json)
            if not isinstance(revisions, list):
                revisions = []
        except (ValueError, TypeError):
            revisions = []
        current_now = now or datetime.now(UTC)
        is_available = bool(db_available)
        fresh = is_available
        status = db_status
        reason = db_reason
        if is_available and self.stale_after_seconds is not None:
            try:
                if not last_sync_utc:
                    raise ValueError("missing last_sync_utc")
                sync_dt = datetime.fromisoformat(last_sync_utc)
                if sync_dt.tzinfo is None:
                    sync_dt = sync_dt.replace(tzinfo=UTC)
                age = (current_now - sync_dt).total_seconds()
                if age > self.stale_after_seconds:
                    status = "stale"
                    is_available = False
                    fresh = False
                    reason = "collector_stale"
            except ValueError:
                status = "unavailable"
                is_available = False
                fresh = False
                reason = "collector_sync_invalid"
        elif not is_available:
            status = db_status or "unavailable"
            fresh = False
            reason = db_reason or "collector_unavailable"

        count_for_empty = (
            committed_events if page_event_count is None else page_event_count
        )
        if not is_available:
            empty_state = "unavailable"
        elif count_for_empty == 0:
            empty_state = "valid_empty"
        else:
            empty_state = "non_empty"

        return {
            "status": status,
            "available": is_available,
            "fresh": fresh,
            "empty_state": empty_state,
            "reason": reason,
            "last_sync_utc": last_sync_utc,
            "high_water_seq": int(high_water_seq),
            "committed_events": int(committed_events),
            "source_revisions": revisions,
        }

    def health(self, *, now: datetime | None = None) -> dict:
        with closing(self._open()[0]) as con:
            generation, _ = con.execute(
                "SELECT generation,cursor_key FROM read_generation"
            ).fetchone()
            collector = self._collector_state(con, now=now)
            return {
                "generation": generation,
                "collector": collector,
                "source_revisions": collector["source_revisions"],
            }

    @staticmethod
    def _rows(con, filters, after, through, limit):
        sql = "SELECT seq,payload FROM event WHERE seq>? AND seq<=?"
        params = [after, through]
        for name, value in sorted(filters.items()):
            sql += " AND json_extract(payload, ?) = ?"
            params.extend(["$." + name, value])
        sql += " ORDER BY seq LIMIT ?"
        params.append(limit)
        return con.execute(sql, params).fetchall()

    @staticmethod
    def _payload_matches(filters: dict, payload: str) -> bool:
        if not filters:
            return True
        try:
            event = json.loads(payload)
        except (ValueError, TypeError):
            return False
        return all(
            isinstance(event.get(name), str) and event.get(name) == value
            for name, value in filters.items()
        )

    @classmethod
    def _stream_scan(
        cls,
        con: sqlite3.Connection,
        filters: dict,
        after: int,
        through: int,
        limit: int,
    ) -> tuple[list[tuple[int, str]], int]:
        """Collect up to ``limit`` matching events and return scan high-water seq."""
        collected: list[tuple[int, str]] = []
        scan_high = after
        cursor = after
        chunk = max(limit, 32)
        while cursor < through and len(collected) < limit:
            raw = con.execute(
                "SELECT seq,payload FROM event WHERE seq>? AND seq<=? "
                "ORDER BY seq LIMIT ?",
                (cursor, through, chunk),
            ).fetchall()
            if not raw:
                scan_high = through
                break
            for seq, payload in raw:
                scan_high = seq
                cursor = seq
                if cls._payload_matches(filters, payload):
                    collected.append((seq, payload))
                    if len(collected) >= limit:
                        break
            if len(collected) >= limit:
                break
        return collected, scan_high

    def page(
        self, filters: dict | None = None, cursor: str | None = None, limit: int = 100
    ) -> dict:
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        filters = filters or {}
        if any(
            k not in FILTERS or not isinstance(v, str) or not v
            for k, v in filters.items()
        ):
            raise ValueError("invalid filter")
        with closing(self._open()[0]) as con:
            generation, key = con.execute(
                "SELECT generation,cursor_key FROM read_generation"
            ).fetchone()
            latest = con.execute("SELECT coalesce(max(seq),0) FROM event").fetchone()[0]
            if cursor:
                state = _decode(cursor, generation, key, "page")
                if filters and filters != state["filters"]:
                    raise CursorExpired("cursor_expired: filters changed")
                filters = state["filters"]
                position, high = state["position"], state["high"]
                if type(high) is not int or high < position or high > latest:
                    raise CursorExpired("cursor_expired: snapshot no longer available")
            else:
                position, high = 0, latest
            rows = self._rows(con, filters, position, high, limit + 1)
            more = len(rows) > limit
            rows = rows[:limit]
            snapshot_rows = self._rows(con, filters, 0, high, -1)
            snapshot_revisions = sorted(
                {
                    json.loads(payload)["provenance"]["source_evidence"]
                    for _, payload in snapshot_rows
                }
            )
            collector = self._collector_state(con, page_event_count=len(rows))
            next_cursor = (
                _encode(
                    {
                        "generation": generation,
                        "mode": "page",
                        "position": rows[-1][0],
                        "high": high,
                        "filters": filters,
                    },
                    key,
                )
                if more
                else None
            )
            stream_cursor = _encode(
                {
                    "generation": generation,
                    "mode": "stream",
                    "position": high,
                    "filters": filters,
                },
                key,
            )
            return {
                "events": [json.loads(payload) for _, payload in rows],
                "next_cursor": next_cursor,
                "stream_cursor": stream_cursor,
                "high_water_seq": high,
                "generation": generation,
                "collector": collector,
                "source_revisions": snapshot_revisions,
            }

    def stream_batch(self, cursor: str, limit: int = 100) -> list[tuple[str, dict | None]]:
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        with closing(self._open()[0]) as con:
            generation, key = con.execute(
                "SELECT generation,cursor_key FROM read_generation"
            ).fetchone()
            state = _decode(cursor, generation, key, "stream")
            latest = con.execute("SELECT coalesce(max(seq),0) FROM event").fetchone()[0]
            if state["position"] > latest:
                raise CursorExpired("cursor_expired: stream position unavailable")
            rows, scan_high = self._stream_scan(
                con, state["filters"], state["position"], latest, limit
            )
            if not rows and scan_high > state["position"]:
                advance = _encode({**state, "position": scan_high}, key)
                return [(advance, None)]
            return [
                (_encode({**state, "position": seq}, key), json.loads(payload))
                for seq, payload in rows
            ]
