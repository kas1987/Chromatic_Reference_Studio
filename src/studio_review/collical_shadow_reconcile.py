"""Rebuild and compare pinned shadow indexes; never opens sources for writing."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from studio_review import collical_calibration_shadow as calibration
from studio_review import collical_gallery_shadow as gallery
from studio_review import collical_voice_shadow as voice


def rows(path: Path) -> dict[str, list[tuple]]:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as con:
        tables = con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        return {
            name: sorted(con.execute(f'SELECT * FROM "{name}"').fetchall())
            for (name,) in tables
        }


def reconcile(manifest: Path, output: Path, references: dict, contract, helper) -> dict:
    manifest = manifest.resolve()
    output = output.resolve()
    if output.is_relative_to(manifest.parent) or output.exists():
        raise ValueError("output must be a new directory outside the snapshot")
    output.mkdir(parents=True)
    builders = {
        "gallery": lambda p: gallery.build_index(manifest, p, contract, helper),
        "calibration": lambda p: calibration.build_index(manifest, p, contract),
        "voice": lambda p: voice.build_index(manifest, p, contract),
    }
    report = {}
    global_ids = set()
    for name, build in builders.items():
        path = output / f"{name}.db"
        counts = build(path)
        fresh = rows(path)
        expected = rows(Path(references[name]))
        if fresh != expected:
            raise ValueError(f"{name}: rebuilt index differs from approved reference")
        for _ in range(2):
            build(path)
            if rows(path) != fresh:
                raise ValueError(f"{name}: replay changed index")
        events = fresh["event"]
        for event_id, payload in events:
            if event_id in global_ids:
                raise ValueError("event identity collision between sources")
            global_ids.add(event_id)
            event = json.loads(payload)
            if event["event_id"] != event_id or contract.validate_event(event):
                raise ValueError(f"{name}: invalid stored event")
        digest = hashlib.sha256(
            json.dumps(events, separators=(",", ":"), ensure_ascii=True).encode()
        ).hexdigest()
        report[name] = {"counts": counts, "event_count": len(events), "event_hash": digest}
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("manifest", "output", "contract", "intake-helper", "gallery", "calibration", "voice"):
        parser.add_argument("--" + arg, required=True, type=Path)
    args = parser.parse_args()
    contract = gallery._load_module(args.contract, "reconcile_contract")
    helper = gallery._load_module(args.intake_helper, "reconcile_intake")
    report = reconcile(args.manifest, args.output, {name: getattr(args, name) for name in ("gallery", "calibration", "voice")}, contract, helper)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
