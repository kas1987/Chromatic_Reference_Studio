"""CLI defaults for scripts/mine_spatial_rigs.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "mine_spatial_rigs.py"


def _load_cli():
    spec = importlib.util.spec_from_file_location("mine_spatial_rigs_cli", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_defaults_to_dry_run(monkeypatch, tmp_path: Path) -> None:
    cli = _load_cli()
    captured: dict[str, object] = {}

    def fake_mine(**kwargs):
        captured.update(kwargs)
        return {"status": "dry_run", "candidates_found": 0, "candidates": []}

    monkeypatch.setattr(cli, "mine_spatial_rigs", fake_mine)
    assert cli.main(["--ref-media-root", str(tmp_path)]) == 0
    assert captured["dry_run"] is True


def test_cli_dry_run_flag_remains_accepted(monkeypatch, tmp_path: Path) -> None:
    cli = _load_cli()
    captured: dict[str, object] = {}

    def fake_mine(**kwargs):
        captured.update(kwargs)
        return {"status": "dry_run", "candidates_found": 0, "candidates": []}

    monkeypatch.setattr(cli, "mine_spatial_rigs", fake_mine)
    assert cli.main(["--ref-media-root", str(tmp_path), "--dry-run"]) == 0
    assert captured["dry_run"] is True


def test_cli_live_and_execute_disable_dry_run(monkeypatch, tmp_path: Path) -> None:
    cli = _load_cli()
    captured: dict[str, object] = {}

    def fake_mine(**kwargs):
        captured.update(kwargs)
        return {"status": "no_new_candidates", "candidates_found": 0, "candidates": []}

    monkeypatch.setattr(cli, "mine_spatial_rigs", fake_mine)
    assert cli.main(["--ref-media-root", str(tmp_path), "--live"]) == 0
    assert captured["dry_run"] is False
    captured.clear()
    assert cli.main(["--ref-media-root", str(tmp_path), "--execute"]) == 0
    assert captured["dry_run"] is False


def test_cli_dry_run_wins_over_live(monkeypatch, tmp_path: Path) -> None:
    cli = _load_cli()
    captured: dict[str, object] = {}

    def fake_mine(**kwargs):
        captured.update(kwargs)
        return {"status": "dry_run", "candidates_found": 0, "candidates": []}

    monkeypatch.setattr(cli, "mine_spatial_rigs", fake_mine)
    assert cli.main(["--ref-media-root", str(tmp_path), "--live", "--dry-run"]) == 0
    assert captured["dry_run"] is True
