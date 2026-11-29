"""Parity tests verifying CANONICAL_ACTS matches canonical_acts.json (ADR-0002)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from reference_studio.acts import CANONICAL_ACTS, load_canonical_acts_contract


def test_canonical_acts_matches_shared_contract(tmp_path: Path) -> None:
    assert len(CANONICAL_ACTS) == 7
    # Inline fallback when canonical_acts.json is absent
    assert load_canonical_acts_contract(tmp_path) == CANONICAL_ACTS

    # Custom contract round-trip
    contract = tmp_path / "canonical_acts.json"
    contract.write_text(
        json.dumps({"schema_version": 1, "canonical_acts": list(CANONICAL_ACTS)}),
        encoding="utf-8",
    )
    assert load_canonical_acts_contract(tmp_path) == CANONICAL_ACTS

    # Live REFERENCE_LIBRARY_ROOT parity when present
    env_root = os.environ.get("REFERENCE_LIBRARY_ROOT", "").strip()
    if env_root:
        live_root = Path(env_root)
    else:
        anchor = Path(__file__).resolve().anchor or "D:\\"
        live_root = Path(anchor) / ".000_AI_Studio_Lib" / "media" / "reference-library"
    if (live_root / "canonical_acts.json").is_file():
        assert load_canonical_acts_contract(live_root) == CANONICAL_ACTS


def test_canonical_acts_matches_versioned_contract_and_sibling() -> None:
    repo = Path(__file__).resolve().parents[1]
    versioned = repo / "contracts" / "canonical_acts.json"
    assert versioned.is_file(), "contracts/canonical_acts.json must be tracked in the repo"
    assert load_canonical_acts_contract(versioned.parent) == CANONICAL_ACTS
    sibling = repo.parent / ".110_Chromatic_Nodes" / "contracts" / "canonical_acts.json"
    if sibling.is_file():
        assert sibling.read_bytes() == versioned.read_bytes(), f"drift vs {sibling}"