"""Unit and CLI tests for `reference_studio.act_depth` (metrics, builder, router gate, sidecars)."""

from __future__ import annotations

import io
import json
import sqlite3
import urllib.error
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from reference_studio.act_depth import (
    GpuTurnBlockedError,
    PlateRecord,
    _map_metrics,
    _outline_edge_density,
    apply_cohort_outliers,
    build_act_depth_review,
    build_sidecars_batch,
    check_router_status,
    cli_main,
    compute_album_uniqueness,
    extract_metrics_and_flags,
    fill_act_depth_sidecars,
    load_shoot_plates,
    render_contact_sheet,
)


def _seed_shoot_library(ref_lib: Path) -> Path:
    ref_lib.mkdir(parents=True, exist_ok=True)
    p1 = ref_lib / "shoots" / "s_one" / "plates" / "001.jpg"
    p2 = ref_lib / "shoots" / "s_one" / "plates" / "002.jpg"
    d1 = ref_lib / "maps" / "depth" / "shoots" / "s_one" / "001.png"
    o1 = ref_lib / "maps" / "outline" / "shoots" / "s_one" / "001.png"
    for target in (p1, p2, d1, o1):
        target.parent.mkdir(parents=True, exist_ok=True)

    Image.new("RGB", (64, 64), (150, 90, 90)).save(p1, format="JPEG")
    Image.new("RGB", (64, 64), (120, 100, 110)).save(p2, format="JPEG")
    Image.new("L", (64, 64), 140).save(d1, format="PNG")
    Image.new("L", (64, 64), 200).save(o1, format="PNG")

    db_path = ref_lib / "reference_library.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE shoot_plates (
            id TEXT PRIMARY KEY,
            canonical_slug TEXT NOT NULL DEFAULT '',
            album_id INTEGER NOT NULL,
            shoot_key TEXT NOT NULL,
            act_group TEXT NOT NULL,
            visual_act TEXT NOT NULL DEFAULT '',
            plate_file TEXT NOT NULL,
            pose_file TEXT NOT NULL DEFAULT '',
            depth_file TEXT NOT NULL DEFAULT '',
            outline_file TEXT NOT NULL DEFAULT '',
            sha256 TEXT NOT NULL DEFAULT '',
            tags_json TEXT NOT NULL DEFAULT '[]'
        );
        """
    )
    conn.execute(
        "INSERT INTO shoot_plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "shoot:s_one:001.jpg",
            "oral__s_one__001",
            1,
            "s_one",
            "oral",
            "blowjob",
            "shoots/s_one/plates/001.jpg",
            "",
            "",
            "",
            "aaa111",
            json.dumps(["pov"]),
        ),
    )
    conn.execute(
        "INSERT INTO shoot_plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "shoot:s_one:002.jpg",
            "oral__s_one__002",
            1,
            "s_one",
            "oral",
            "blowjob",
            "shoots/s_one/plates/002.jpg",
            "",
            "",
            "",
            "bbb222",
            json.dumps(["rare_angle_tag"]),
        ),
    )
    # Second shoot missing depth on both plates -> triggers needs_depth_batch
    p3 = ref_lib / "shoots" / "s_two" / "plates" / "003.jpg"
    p3.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), (100, 110, 120)).save(p3, format="JPEG")
    conn.execute(
        "INSERT INTO shoot_plates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "shoot:s_two:003.jpg",
            "body_only__s_two__003",
            2,
            "s_two",
            "body_only",
            "nude_posed",
            "shoots/s_two/plates/003.jpg",
            "",
            "",
            "",
            "ccc333",
            json.dumps(["studio"]),
        ),
    )
    conn.commit()
    conn.close()
    return db_path


def test_map_metrics_nonzero_on_gradient() -> None:
    gray = np.linspace(0, 255, 256, dtype=np.float32).reshape(16, 16)
    m = _map_metrics(gray)
    assert m["dynamic_range"] > 50.0
    assert m["laplacian_var"] >= 0.0


def test_outline_edge_density_on_line_art() -> None:
    img = Image.new("L", (64, 64), 0)
    for y in range(64):
        img.putpixel((32, y), 255)
    gray = np.asarray(img, dtype=np.float32)
    density = _outline_edge_density(gray)
    assert density > 0.5


def test_cohort_outlier_flags_extreme_depth() -> None:
    recs = []
    for i in range(8):
        rec = PlateRecord(
            record_id=f"s/p{i}",
            shoot_key="s",
            album_id="1",
            act_group="oral",
            visual_act="",
            plate_rel=f"shoots/s/plates/p{i}.jpg",
            paths={},
            tags=[],
            lanes=[],
        )
        rec.metrics["depth"] = {"dynamic_range": {"value": 40.0 + i}}
        recs.append(rec)
    flat = PlateRecord(
        record_id="s/flat",
        shoot_key="s",
        album_id="1",
        act_group="oral",
        visual_act="",
        plate_rel="shoots/s/plates/flat.jpg",
        paths={},
        tags=[],
        lanes=[],
    )
    flat.metrics["depth"] = {"dynamic_range": {"value": 2.0}}
    recs.append(flat)
    apply_cohort_outliers(recs)
    assert "depth_outlier_flat" in flat.flags


def test_load_score_uniqueness_and_sheet(tmp_path: Path) -> None:
    ref_lib = tmp_path / "ref_lib"
    _seed_shoot_library(ref_lib)

    recs = load_shoot_plates(ref_lib)
    assert len(recs) == 3
    for rec in recs:
        extract_metrics_and_flags(ref_lib, rec)

    by_id = {r.record_id: r for r in recs}
    assert "missing_depth" not in by_id["s_one/001"].flags
    assert "missing_depth" in by_id["s_one/002"].flags
    assert "missing_outline" not in by_id["s_one/001"].flags

    uniq = compute_album_uniqueness(recs)
    assert uniq["s_one"]["confidence"] == "medium"

    sheet_path = tmp_path / "sheet.png"
    render_contact_sheet(ref_lib, recs, title="oral", out_path=sheet_path, max_rows=3)
    assert sheet_path.is_file()


def test_build_act_depth_review_and_cli_build(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ref_lib = tmp_path / "ref_lib"
    _seed_shoot_library(ref_lib)

    summary = build_act_depth_review(ref_lib)
    assert summary["plate_rows"] == 3
    assert summary["shoot_count"] == 2
    assert summary["missing_depth"] == 2
    assert summary["confidence_tier"] == "verified_cpu"

    out_dir = ref_lib / "prototypes" / "act_depth_review"
    assert (out_dir / "act_depth_plates.jsonl").is_file()
    assert (out_dir / "act_depth_albums.jsonl").is_file()
    assert (out_dir / "albums_needs_depth.jsonl").is_file()
    assert (out_dir / "by_act" / "oral.jsonl").is_file()
    assert (out_dir / "sheets" / "oral_act_depth.png").is_file()
    assert (out_dir / "act_depth_summary.json").is_file()

    rc = cli_main(["build", "--root", str(ref_lib), "--shoot", "s_one"])
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["plate_rows"] == 2
    assert cli_out["shoot_count"] == 1


class _FakeHttpResp(io.BytesIO):
    def __enter__(self) -> _FakeHttpResp:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


@pytest.mark.parametrize("holder", ["lmstudio", "ollama", "mixed"])
def test_router_fail_closed_blocks_non_comfy_holders(
    monkeypatch: pytest.MonkeyPatch, holder: str
) -> None:
    def _fake_open(req: object, timeout: float = 1.5) -> _FakeHttpResp:
        del req, timeout
        return _FakeHttpResp(json.dumps({"holder": holder}).encode("utf-8"))

    monkeypatch.setattr("urllib.request.urlopen", _fake_open)
    with pytest.raises(GpuTurnBlockedError):
        check_router_status()


def test_router_fail_closed_on_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise_err(req: object, timeout: float = 1.5) -> object:
        del req, timeout
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr("urllib.request.urlopen", _raise_err)
    with pytest.raises(GpuTurnBlockedError):
        check_router_status()

    ok = check_router_status(allow_unreachable=True)
    assert ok["allowed"] is True
    assert ok["mode"] == "offline_override"


def test_build_sidecars_batch_and_cli_fill_sidecars(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ref_lib = tmp_path / "ref_lib"
    _seed_shoot_library(ref_lib)
    build_act_depth_review(ref_lib)

    plate2 = ref_lib / "shoots" / "s_one" / "plates" / "002.jpg"
    report = build_sidecars_batch(
        ref_lib,
        [plate2],
        preprocessor_fn=lambda img: {
            "pose": Image.new("L", img.size, 64),
            "depth": Image.new("L", img.size, 192),
            "extractor": "test_custom",
        },
    )
    assert report["made"] == 1
    assert report["extractor"] == "test_custom"
    assert (ref_lib / "maps" / "pose" / "shoots" / "s_one" / "002.png").is_file()
    assert (ref_lib / "maps" / "depth" / "shoots" / "s_one" / "002.png").is_file()

    # Second pass skips existing sidecars
    report2 = build_sidecars_batch(
        ref_lib,
        [plate2],
        preprocessor_fn=lambda img: (img, img),
    )
    assert report2["skipped"] == 1
    assert report2["made"] == 0

    # Router blocks fill-sidecars CLI when lmstudio owns GPU
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=1.5: _FakeHttpResp(b'{"holder": "lmstudio"}'),
    )
    rc_blocked = cli_main(["fill-sidecars", "--root", str(ref_lib)])
    assert rc_blocked == 1
    assert "blocked" in capsys.readouterr().err.lower()

    # The shared interpreter may have optional model packages installed.
    def no_native(*args):
        pytest.fail("CPU fallback must not initialize native models")

    monkeypatch.setattr("reference_studio.act_depth.SidecarExtractorSession._run_da3", no_native)
    monkeypatch.setattr("reference_studio.act_depth.SidecarExtractorSession._ensure_aux", no_native)
    # Router allows comfy and fills remaining missing s_two plate via CPU fallback
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=1.5: _FakeHttpResp(b'{"holder": "comfy"}'),
    )
    rc_ok = cli_main(["fill-sidecars", "--root", str(ref_lib), "--limit", "1"])
    assert rc_ok == 0
    fill_json = json.loads(capsys.readouterr().out)
    assert fill_json["made"] == 1
    assert fill_json["extractor"] == "dog_fallback"
    assert fill_json["router_status"]["holder"] == "comfy"
    assert (ref_lib / "prototypes" / "act_depth_review" / "depth_fill_report.json").is_file()

    # Direct helper call works cleanly too
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=1.5: _FakeHttpResp(b'{"holder": "comfy"}'),
    )
    direct = fill_act_depth_sidecars(ref_lib, limit=1)
    assert direct["skipped"] >= 1


def test_numpy_import_independent_of_opencv(monkeypatch: pytest.MonkeyPatch) -> None:
    """Custom array and tensor conversion must work when OpenCV is not installed."""
    import builtins
    import importlib

    import reference_studio.act_depth as act_depth

    real_import = builtins.__import__

    def guarded(name, globals=None, locals=None, fromlist=(), level=0):  # noqa: A002
        if name == "cv2":
            raise ImportError("opencv is absent")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", guarded)
    reloaded = importlib.reload(act_depth)
    try:
        assert reloaded.np is not None
        assert reloaded.cv2 is None
        array = np.zeros((2, 3, 3), dtype=np.uint8)
        array[0, 0] = (8, 9, 10)
        image = reloaded._coerce_pil_image(array)
        assert image.size == (3, 2)
        assert image.getpixel((0, 0)) == (8, 9, 10)

        class _Tensor:
            def __init__(self, arr: np.ndarray) -> None:
                self.arr = arr

            def unsqueeze(self, _axis: int) -> _Tensor:
                return self

        class _Torch:
            @staticmethod
            def from_numpy(arr: np.ndarray) -> _Tensor:
                return _Tensor(arr)

        real_import_module = reloaded.importlib.import_module

        def import_module(name: str):
            if name == "torch":
                return _Torch
            return real_import_module(name)

        monkeypatch.setattr(reloaded.importlib, "import_module", import_module)
        tensor = reloaded._to_comfy_image_tensor(Image.new("RGB", (2, 2), (1, 2, 3)))
        assert tensor.arr.shape == (2, 2, 3)
        assert tensor.arr.dtype == np.float32
    finally:
        monkeypatch.undo()
        importlib.reload(act_depth)
