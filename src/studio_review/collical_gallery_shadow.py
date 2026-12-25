"""Build a disposable Collical gallery index from pinned SQLite snapshots."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ValueError(f"Cannot load {name} from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _snapshot(manifest_dir: Path, entry: dict[str, Any]) -> Path:
    if entry.get("status") != "ok":
        raise ValueError("source_missing")
    path = (manifest_dir / entry["snapshot"]).resolve()
    if not path.is_relative_to(manifest_dir.resolve()):
        raise ValueError("snapshot_path_invalid")
    if not path.is_file():
        raise ValueError("snapshot_missing")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != entry.get("sha256"):
        raise ValueError("snapshot_hash_mismatch")
    return path


def _open_snapshot(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        con.execute("BEGIN")
        if con.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError("source_corrupt")
        return con
    except BaseException:
        con.close()
        raise


def _registered(path: Path, slug: str) -> int:
    with closing(_open_snapshot(path)) as con:
        required = {"slug", "asset_id", "asset_status"}
        columns = {row[1] for row in con.execute("PRAGMA table_info(image_file)")}
        if not required <= columns:
            raise ValueError("schema_incompatible")
        return con.execute(
            "SELECT COUNT(DISTINCT asset_id) FROM image_file "
            "WHERE slug = ? AND asset_status = 'present' AND asset_id != ''",
            (slug,),
        ).fetchone()[0]


def _central_slugs(path: Path) -> set[str]:
    with closing(_open_snapshot(path)) as con:
        required = {"slug", "asset_id", "asset_status"}
        columns = {row[1] for row in con.execute("PRAGMA table_info(image_file)")}
        if not required <= columns:
            raise ValueError("schema_incompatible")
        slugs = {row[0] for row in con.execute("SELECT DISTINCT slug FROM image_file")}
    if any(
        not isinstance(slug, str)
        or not re.fullmatch(r"[A-Za-z0-9_.-]+", slug)
        or slug.startswith((".", "_"))
        for slug in slugs
    ):
        raise ValueError("invalid_source_slug")
    return slugs


def _visual_components_match(rows: list[tuple]) -> bool:
    """Check producer dHash connected components, with blank hashes as singletons."""
    parents = list(range(len(rows)))
    buckets: dict[tuple[int, int], list[tuple[int, int]]] = {}

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    for index, (_, _, digest) in enumerate(rows):
        if digest == "":
            continue
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{16}", digest):
            return False
        value = int(digest, 16)
        # Any two 64-bit hashes at distance <= 5 share one of six disjoint blocks.
        for part in range(6):
            width = 11 if part < 4 else 10
            shift = part * 11 if part < 4 else 44 + (part - 4) * 10
            key = (part, (value >> shift) & ((1 << width) - 1))
            for other_index, other_value in buckets.get(key, []):
                if (value ^ other_value).bit_count() <= 5:
                    parents[find(index)] = find(other_index)
            buckets.setdefault(key, []).append((index, value))

    component_representatives: dict[int, str] = {}
    representative_components: dict[str, int] = {}
    for index, (_, representative, _) in enumerate(rows):
        component = find(index)
        if (
            component in component_representatives
            and component_representatives[component] != representative
        ):
            return False
        if (
            representative in representative_components
            and representative_components[representative] != component
        ):
            return False
        component_representatives[component] = representative
        representative_components[representative] = component
    return True


def _keepers(
    path: Path, slug: str, intake_helper: Any
) -> tuple[tuple[int | None, str | None], tuple[int | None, str | None]]:
    with closing(_open_snapshot(path)) as con:
        columns = {row[1] for row in con.execute("PRAGMA table_info(image)")}
        exact_required = {"relative_path", "sha256", "role", "keeper_path"}
        visual_required = {"relative_path", "visual_keeper_path", "dhash"}
        if not exact_required <= columns and not visual_required <= columns:
            return (None, "schema_incompatible"), (None, "schema_incompatible")
        row_count = con.execute("SELECT COUNT(*) FROM image").fetchone()[0]
        if not row_count:
            if not intake_helper.completed_empty_intake(path, slug):
                return (None, "empty_completion_unverified"), (
                    None,
                    "empty_completion_unverified",
                )
            return (0, None), (0, None)

        exact = (None, "schema_incompatible")
        if exact_required <= columns:
            rows = con.execute(
                "SELECT relative_path, sha256, role, keeper_path FROM image"
            ).fetchall()
            groups: dict[str, list[tuple]] = {}
            bad = len({row[0] for row in rows}) != len(rows)
            for row in rows:
                if any(not isinstance(value, str) or not value for value in row):
                    bad = True
                    continue
                groups.setdefault(row[1], []).append(row)
            for group in groups.values():
                keepers = [row for row in group if row[2] == "keeper"]
                if len(keepers) != 1:
                    bad = True
                    continue
                if any(
                    row[2] not in {"keeper", "duplicate"} or row[3] != keepers[0][0]
                    for row in group
                ):
                    bad = True
            exact = (None, "keeper_integrity_failure") if bad else (len(groups), None)

        visual = (None, "schema_incompatible")
        if visual_required <= columns:
            rows = con.execute(
                "SELECT relative_path, visual_keeper_path, dhash FROM image"
            ).fetchall()
            by_path = {
                path_value: representative for path_value, representative, _ in rows
            }
            bad = len(by_path) != len(rows)
            for path_value, representative, _ in rows:
                if not isinstance(path_value, str) or not path_value:
                    bad = True
                if (
                    not isinstance(representative, str)
                    or not representative
                    or by_path.get(representative) != representative
                ):
                    bad = True
            if not bad and not _visual_components_match(rows):
                bad = True
            visual = (
                (None, "keeper_integrity_failure")
                if bad
                else (
                    sum(
                        path_value == representative
                        for path_value, representative, _ in rows
                    ),
                    None,
                )
            )
        return exact, visual


def _measure(fn, *args):
    try:
        return fn(*args), None
    except sqlite3.DatabaseError as exc:
        if getattr(exc, "sqlite_errorcode", None) in {
            sqlite3.SQLITE_CORRUPT,
            sqlite3.SQLITE_NOTADB,
        }:
            return None, "source_corrupt"
        return None, "source_unreadable"
    except (OSError, sqlite3.Error, KeyError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else "source_unreadable"
        if reason in {"snapshot_hash_mismatch", "snapshot_path_invalid"}:
            raise
        return None, reason


def _event(
    slug: str,
    name: str,
    value: int | None,
    reason: str | None,
    entry: dict[str, Any],
    timestamp: str,
) -> dict[str, Any]:
    source = entry.get("sha256") or "missing"
    identity = hashlib.sha256(
        f"{source}\0{slug}\0{name}\0{timestamp}\0{reason or 'available'}".encode()
    ).hexdigest()
    metric = {
        "value": value,
        "confidence": "abstained" if reason else "high",
        "reliable": not bool(reason),
        "source": "snapshot:" + source,
        "unit": "count",
    }
    if reason:
        metric["unavailable_reason"] = reason
    return {
        "schema_version": 1,
        "event_id": "gallery:" + identity,
        "producer": "atlas_gallery"
        if name == "gallery.registered_images"
        else "atlas_intake",
        "observed_at": timestamp,
        "run_id": None,
        "slug": slug,
        "cell_key": None,
        "stage": "gallery.snapshot",
        "metrics": {name: metric},
        "confidence_tier": "verified_cpu",
        "provenance": {
            "written_by": "collical_gallery_shadow",
            "source_evidence": "sha256:" + source
            if source != "missing"
            else "urn:source:missing",
            "supersedes_id": None,
        },
    }


def build_index(
    manifest_path: Path, index_path: Path, contract: Any, intake_helper: Any
) -> dict:
    """Index only manifest-pinned snapshots; repeat runs are idempotent."""
    manifest_path = manifest_path.resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = {entry["name"]: entry for entry in manifest["entries"]}
    central = entries["central_gallery"]
    profiles = [
        entry for entry in manifest["entries"] if entry["name"].startswith("profile/")
    ]
    if not profiles:
        raise ValueError("manifest contains no profile snapshots")
    resolved_index = index_path.resolve()
    if resolved_index.is_relative_to(manifest_path.parent):
        raise ValueError("index must be outside the snapshot directory")
    if any(
        resolved_index == Path(entry["source"]).resolve()
        for entry in manifest["entries"]
        if entry.get("source")
    ):
        raise ValueError("index must not be a source database")
    central_path, central_error = _measure(_snapshot, manifest_path.parent, central)
    by_slug = {entry["name"].split("/", 1)[1]: entry for entry in profiles}
    if len(by_slug) != len(profiles):
        raise ValueError("duplicate_profile_manifest_entries")
    if central_path is not None:
        central_slugs, scope_error = _measure(_central_slugs, central_path)
        if scope_error == "invalid_source_slug":
            raise ValueError(scope_error)
        if scope_error:
            central_error = scope_error
        else:
            for slug in central_slugs:
                by_slug.setdefault(
                    slug, {"name": f"profile/{slug}", "status": "missing"}
                )
    events = []
    for slug, entry in sorted(by_slug.items()):
        if central_error:
            registered, registered_error = None, central_error
        else:
            registered, registered_error = _measure(_registered, central_path, slug)
        profile_path, profile_error = _measure(_snapshot, manifest_path.parent, entry)
        if profile_error:
            exact, visual = (None, profile_error), (None, profile_error)
        else:
            keepers, keeper_error = _measure(
                _keepers, profile_path, slug, intake_helper
            )
            if keeper_error:
                exact, visual = (None, keeper_error), (None, keeper_error)
            else:
                exact, visual = keepers
        if (
            exact[1] == "keeper_integrity_failure"
            or visual[1] == "keeper_integrity_failure"
        ):
            raise ValueError(f"keeper_integrity_failure for {slug}")
        measures = [
            ("gallery.registered_images", registered, registered_error, central),
            ("gallery.exact_keepers", exact[0], exact[1], entry),
            ("gallery.visual_keepers", visual[0], visual[1], entry),
        ]
        if profile_path is not None:
            _snapshot(manifest_path.parent, entry)
        for name, value, reason, source in measures:
            event = _event(slug, name, value, reason, source, manifest["created_utc"])
            errors = contract.validate_event(event)
            if errors:
                raise ValueError(f"event validation failed: {errors}")
            events.append(event)
    if central_path is not None:
        _snapshot(manifest_path.parent, central)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    existed = index_path.exists()
    with closing(sqlite3.connect(index_path)) as con, con:
        if existed:
            tables = {
                row[0]
                for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if tables != {"event", "shadow_metadata"}:
                raise ValueError("existing index is not a gallery shadow index")
            if con.execute("SELECT kind FROM shadow_metadata").fetchall() != [
                ("collical-gallery-v1",)
            ]:
                raise ValueError("existing index is not a gallery shadow index")
        else:
            con.execute("CREATE TABLE shadow_metadata (kind TEXT NOT NULL)")
            con.execute("INSERT INTO shadow_metadata VALUES ('collical-gallery-v1')")
            con.execute(
                "CREATE TABLE event (event_id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
            )
        for event in events:
            payload = json.dumps(
                event, sort_keys=True, separators=(",", ":"), allow_nan=False
            )
            row = con.execute(
                "SELECT payload FROM event WHERE event_id = ?", (event["event_id"],)
            ).fetchone()
            if row is not None and row[0] != payload:
                raise ValueError("event_id_conflict")
            con.execute(
                "INSERT OR IGNORE INTO event VALUES (?, ?)",
                (event["event_id"], payload),
            )
        con.commit()
    return {
        "events": len(events),
        "profiles": len(by_slug),
        "unavailable": sum(
            next(iter(e["metrics"].values()))["value"] is None for e in events
        ),
    }


def query_events(index_path: Path, slug: str) -> list[dict[str, Any]]:
    """Read committed shadow events for one exact slug without opening a writer."""
    with closing(
        sqlite3.connect(index_path.resolve().as_uri() + "?mode=ro", uri=True)
    ) as con:
        rows = con.execute("SELECT payload FROM event ORDER BY event_id").fetchall()
    return [
        event
        for (payload,) in rows
        if (event := json.loads(payload)).get("slug") == slug
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--index", required=True, type=Path)
    parser.add_argument("--contract", required=True, type=Path)
    parser.add_argument("--intake-helper", required=True, type=Path)
    args = parser.parse_args()
    contract = _load_module(args.contract, "collical_shadow_contract")
    helper = _load_module(args.intake_helper, "collical_shadow_intake")
    print(
        json.dumps(build_index(args.manifest, args.index, contract, helper), indent=2)
    )


if __name__ == "__main__":
    main()
