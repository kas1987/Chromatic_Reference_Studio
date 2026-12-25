"""Served tagger and coverage HTML contracts for boot, chrome, and save."""

from __future__ import annotations

from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from reference_studio.server import create_app


def _between(html: str, start: str, end: str) -> str:
    chunk = html.split(start, 1)[1]
    return chunk.split(end, 1)[0]


@pytest.mark.asyncio
async def test_tagger_boot_and_chrome_are_served(tmp_path: Path) -> None:
    ref_lib = tmp_path / "ref_lib"
    ref_lib.mkdir()
    app = create_app(db_path=ref_lib / "reference_library.db", ref_lib_root=ref_lib)

    async with TestClient(TestServer(app)) as client:
        home = await client.get("/")
        assert home.status == 200
        html = await home.text()

        assert 'data-open="human"' in html
        assert 'data-open="act"' not in html
        assert 'aria-label="Depth and masks" href="#canvas"' in html or (
            'href="#canvas"' in html and 'aria-label="Depth and masks"' in html
        )
        assert 'id="canvas-panel"' in html
        opener = _between(html, "function openCanvasFromLocation()", "function ")
        assert 'getElementById("canvas-panel")' in opener
        assert ".open = true" in opener
        assert 'hash === "canvas"' in opener or 'hash == "canvas"' in opener
        assert 'panel === "canvas"' in opener

        assert 'clampSpan(localStorage.getItem("crs.albums"), 180, 480, 240)' in html
        assert 'clampSpan(localStorage.getItem("crs.tags"), 240, 560, 300)' in html
        assert 'addEventListener("pointercancel"' in html
        assert "album-nocover" in html
        assert ".left-shut .album-row.album-nocover .album-name" in html

        filters = _between(html, "async function fetchFilters()", "function selectAlbum")
        assert "paintAlbums()" not in filters
        init = _between(html, "(async function init()", "})();")
        assert init.index("applyBootQuery") < init.index("paintAlbums")
        assert init.index("paintAlbums") < init.index("fetchPlates")
        boot = _between(html, "function applyBootQuery()", "function ")
        assert 'q.get("status_filter")' in boot
        assert 'getElementById("f-status")' in boot
        assert 'q.get("act_group")' in boot

        plates = _between(html, "async function fetchPlates", "function applyBootQuery")
        assert "Plate is not in this list" in html
        assert "state.idx = null" in plates
        assert "state.linkedMiss" in plates

        bound = _between(html, "function boundHumanAct", "function ")
        assert bound.index("stored_act") < bound.index("human_act")
        assert bound.index("human_act") < bound.index("training_act")
        assert "cur.act_group" not in bound
        assert "human_act: boundHumanAct(cur)" in html
        assert "state.tag.human_act || cur.act_group" not in html

        assert "blockedSecondary(state.tag.act_site, state.tag.human_act)" in html
        assert "blockedSecondary(state.tag.act_site, currentActGroup())" not in html
        assert "alignHumanTag();" in html
        start = 0
        seen_align = 0
        while True:
            at = html.find("alignHumanTag();", start)
            if at < 0:
                break
            seen_align += 1
            assert "pruneTag();" in html[at : at + 80]
            start = at + len("alignHumanTag();")
        assert seen_align >= 1

        save = _between(html, "async function saveCurrentTag", "function normPt")
        assert "if (state.saving) return;" in save
        assert "state.saving = true" in save
        assert save.index("dropIllegalStrokes") < save.index('fetch("/api/tag"')
        stroke_fn = _between(html, "function dropIllegalStrokes", "function ")
        assert "channelLegal(st.channel)" in stroke_fn
        assert "act_group:" not in save
        assert "actions: [...state.tag.actions]" in save
        assert "cast_tier: state.tag.cast_tier" in save
        assert "pov: state.tag.pov" in save
        assert "human_act: state.tag.human_act," in save

        coverage = await client.get("/coverage")
        assert coverage.status == 200
        draw = _between(await coverage.text(), "function draw()", "filter.addEventListener")
        assert "innerHTML" not in draw
        assert "textContent" in draw
        assert "atlas_slug" in draw
        assert "tagged_acts" in draw
