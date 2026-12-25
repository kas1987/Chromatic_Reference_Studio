from __future__ import annotations

import asyncio
import importlib.util
import json
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastmcp import Client

from studio_review import collical_calibration_shadow as calibration
from studio_review import collical_shadow_delivery as delivery
from studio_review.collical_gallery_shadow import _load_module
from studio_review.collical_http import ShadowReadServer
from studio_review.collical_reads import ReadIndex
from tests.collical_fixtures import Contract, make_manifest


@pytest.fixture
def service(tmp_path, monkeypatch):
    capture, index = tmp_path / "capture.db", tmp_path / "index.db"
    delivery.initialize(capture, "capture")
    delivery.initialize(index, "index")
    manifest = make_manifest(tmp_path, "first")
    adapter = tmp_path / "adapter.db"
    calibration.build_index(manifest, adapter, Contract())
    delivery.capture_shadow_index(capture, adapter, Contract())
    delivery.deliver(capture, index, Contract())
    server = ShadowReadServer(("127.0.0.1", 0), index)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("COLLICAL_SHADOW_READ_URL", url)
    try:
        yield tmp_path, capture, index, url
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def get(url, params=None, headers=None):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(request, timeout=4) as response:
        return response.read().decode()


def hub_module():
    path = Path(r"D:\.110_Chromatic_Nodes\studio-memory-hub\studio_memory_mcp.py")
    if not path.is_file():
        pytest.skip("sibling hub checkout unavailable")
    spec = importlib.util.spec_from_file_location("shadow_test_hub", path)
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def http_status(url):
    try:
        with urllib.request.urlopen(url, timeout=4) as response:
            return response.status, dict(response.headers), response.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read().decode()


def test_http_mcp_fixed_high_water_and_cursor_expiry(service):
    tmp, capture, index, url = service
    hub = hub_module()
    params = {"limit": 1, "producer": "calibration"}
    first = json.loads(get(url + "/collical/events", params))

    async def query():
        async with Client(hub.mcp) as client:
            result = (await client.call_tool("query_collical_shadow", params)).data
            example = first["events"][0]
            for field in ("producer", "stage", "run_id", "slug", "cell_key"):
                selected = {field: example[field]}
                http = json.loads(get(url + "/collical/events", selected))
                mcp = (await client.call_tool("query_collical_shadow", selected)).data
                assert mcp == http
                assert all(event[field] == example[field] for event in mcp["events"])
            return result

    assert asyncio.run(query()) == first
    late = make_manifest(tmp, "late")
    adapter = tmp / "later.db"
    calibration.build_index(late, adapter, Contract())
    delivery.capture_shadow_index(capture, adapter, Contract())
    delivery.deliver(capture, index, Contract())
    second = json.loads(
        get(url + "/collical/events", {"cursor": first["next_cursor"], "limit": 1})
    )
    assert len(first["events"]) == len(second["events"]) == 1
    assert second["next_cursor"] is None
    assert second["stream_cursor"] == first["stream_cursor"]
    assert len(json.loads(get(url + "/collical/events"))["events"]) == 4
    with pytest.raises(urllib.error.HTTPError) as error:
        get(url + "/collical/events", {"cursor": first["next_cursor"], "slug": "other"})
    assert error.value.code == 410
    with closing(sqlite3.connect(index)) as con:
        con.execute("UPDATE read_generation SET generation='replacement'")
        con.commit()
    with pytest.raises(urllib.error.HTTPError) as error:
        get(url + "/collical/events", {"cursor": first["next_cursor"]})
    assert error.value.code == 410
    assert json.load(error.value)["recovery"] == "start_new_snapshot"


def test_sse_reconnect_during_ingestion_and_outage(service):
    tmp, capture, index, url = service
    snapshot = json.loads(get(url + "/collical/events"))
    cursor = snapshot["stream_cursor"]
    late = make_manifest(tmp, "late")
    adapter = tmp / "late.db"
    calibration.build_index(late, adapter, Contract())
    delivery.capture_shadow_index(capture, adapter, Contract())
    with closing(sqlite3.connect(index)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        with pytest.raises(sqlite3.OperationalError):
            delivery.deliver(capture, index, Contract())
        with pytest.raises(urllib.error.HTTPError) as error:
            get(url + "/collical/events")
        assert error.value.code == 503
        lock.rollback()
    delivery.deliver(capture, index, Contract())
    batch = get(url + "/collical/events/stream", {"cursor": cursor})
    ids = [line[4:] for line in batch.splitlines() if line.startswith("id: ")]
    events = [
        json.loads(line[6:]) for line in batch.splitlines() if line.startswith("data: ")
    ]
    assert len(ids) == len(events) == 2
    replay = get(url + "/collical/events/stream", {"cursor": cursor})
    replay_events = [
        json.loads(line[6:])
        for line in replay.splitlines()
        if line.startswith("data: ")
    ]
    assert {e["event_id"] for e in events + replay_events} == {
        e["event_id"] for e in events
    }
    resumed = get(
        url + "/collical/events/stream", {"cursor": cursor}, {"Last-Event-ID": ids[-1]}
    )
    assert "data: " not in resumed


def test_independent_mcp_disable_and_catch_up(service, monkeypatch):
    tmp, capture, index, url = service
    hub = hub_module()

    async def query():
        async with Client(hub.mcp) as client:
            return (await client.call_tool("query_collical_shadow", {})).data

    original = asyncio.run(query())
    monkeypatch.delenv("COLLICAL_SHADOW_READ_URL")
    assert asyncio.run(query()) == {"error": "shadow_reader_unavailable"}
    assert json.loads(get(url + "/collical/events")) == original
    late = make_manifest(tmp, "catchup")
    adapter = tmp / "catchup.db"
    calibration.build_index(late, adapter, Contract())
    delivery.capture_shadow_index(capture, adapter, Contract())
    delivery.deliver(capture, index, Contract())
    monkeypatch.setenv("COLLICAL_SHADOW_READ_URL", url)
    assert asyncio.run(query()) == json.loads(get(url + "/collical/events"))
    assert len(asyncio.run(query())["events"]) == 4


def test_sse_multiple_batches_have_no_gaps(service):
    _, capture, index, url = service
    snapshot = json.loads(get(url + "/collical/events"))
    template = snapshot["events"][0]
    new_events = []
    for number in range(105):
        event = json.loads(json.dumps(template))
        event["event_id"] = f"late-{number:03d}"
        new_events.append(event)
    delivery.capture_batch(capture, new_events, Contract())
    delivery.deliver(capture, index, Contract())
    cursor = snapshot["stream_cursor"]
    received = []
    for _ in range(2):
        body = get(url + "/collical/events/stream", {"cursor": cursor})
        ids = [line[4:] for line in body.splitlines() if line.startswith("id: ")]
        received.extend(
            json.loads(line[6:])
            for line in body.splitlines()
            if line.startswith("data: ")
        )
        cursor = ids[-1]
    assert len(received) == 105
    assert {event["event_id"] for event in received} == {
        event["event_id"] for event in new_events
    }


def test_stream_batch_cursor_advances_past_filtered_rows(service):
    _, capture, index, url = service
    snapshot = json.loads(get(url + "/collical/events"))
    template = snapshot["events"][0]
    producer = template["producer"]
    filtered = json.loads(get(url + "/collical/events", {"producer": producer}))
    stream_cursor = filtered["stream_cursor"]

    noise = []
    for i in range(3):
        event = json.loads(json.dumps(template))
        event["event_id"] = f"noise-{i}"
        event["producer"] = "other-producer"
        noise.append(event)
    delivery.capture_batch(capture, noise, Contract())
    delivery.deliver(capture, index, Contract())

    read_index = ReadIndex(index)
    advanced = read_index.stream_batch(stream_cursor, limit=10)
    assert len(advanced) == 1
    assert advanced[0][1] is None
    follow_up = read_index.stream_batch(advanced[0][0], limit=10)
    assert follow_up == []


def test_real_sources_http_mcp_parity(tmp_path, monkeypatch):
    base = Path(r"D:\.115_Chromatic_Reference_Studio\.scratch")
    paths = [
        base / "collical-gallery-shadow/shadow-v3.db",
        base / "collical-calibration-shadow/shadow-v3.db",
        base / "collical-voice-shadow/shadow.db",
    ]
    contract_path = Path(
        r"D:\.110_Chromatic_Nodes\studio-memory-hub\collical_contract.py"
    )
    if not contract_path.is_file() or not all(path.is_file() for path in paths):
        pytest.skip("retained shadow evidence unavailable")
    contract = _load_module(contract_path, "read_test_contract")
    capture, index = tmp_path / "capture.db", tmp_path / "index.db"
    delivery.initialize(capture, "capture")
    delivery.initialize(index, "index")
    assert [
        delivery.capture_shadow_index(capture, path, contract) for path in paths
    ] == [474, 140, 0]
    assert delivery.deliver(capture, index, contract) == 614
    server = ShadowReadServer(("127.0.0.1", 0), index)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("COLLICAL_SHADOW_READ_URL", url)
    hub = hub_module()
    events = []

    async def compare():
        async with Client(hub.mcp) as client:
            cursor = None
            while True:
                params = {"limit": 200}
                if cursor:
                    params["cursor"] = cursor
                http = json.loads(get(url + "/collical/events", params))
                mcp = (await client.call_tool("query_collical_shadow", params)).data
                assert http == mcp
                events.extend(http["events"])
                cursor = http["next_cursor"]
                if cursor is None:
                    break

    try:
        asyncio.run(compare())
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert len(events) == len({event["event_id"] for event in events}) == 614
    unavailable = [
        metric
        for event in events
        for name, metric in event["metrics"].items()
        if name.startswith("gallery.") and metric["value"] is None
    ]
    assert len(unavailable) == 48
    assert all(metric.get("unavailable_reason") for metric in unavailable)
    assert all(event["provenance"]["source_evidence"] for event in events)


def test_collector_freshness_unavailable_vs_valid_empty_http_and_mcp(
    tmp_path, monkeypatch
):
    capture, index = tmp_path / "capture.db", tmp_path / "index.db"
    delivery.initialize(capture, "capture")
    delivery.initialize(index, "index")
    server = ShadowReadServer(("127.0.0.1", 0), index, stale_after_seconds=300.0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("COLLICAL_SHADOW_READ_URL", url)
    hub = hub_module()

    async def mcp_both(params=None):
        async with Client(hub.mcp) as client:
            ev = (await client.call_tool("query_collical_shadow", params or {})).data
            hl = (await client.call_tool("get_collical_shadow_health", {})).data
            return ev, hl

    try:
        # 1. Before any collector sync: unavailable (NOT valid_empty)
        ev_http = json.loads(get(url + "/collical/events"))
        hl_http = json.loads(get(url + "/collical/health"))
        ev_mcp, hl_mcp = asyncio.run(mcp_both())
        assert ev_http == ev_mcp
        assert hl_http == hl_mcp
        assert ev_http["events"] == []
        assert ev_http["collector"]["status"] == "unavailable"
        assert ev_http["collector"]["available"] is False
        assert ev_http["collector"]["empty_state"] == "unavailable"
        assert ev_http["collector"]["reason"] == "collector_not_synced"

        # 2. Empty capture delivered: valid_empty
        assert delivery.deliver(capture, index, Contract()) == 0
        ev_http = json.loads(get(url + "/collical/events"))
        hl_http = json.loads(get(url + "/collical/health"))
        ev_mcp, hl_mcp = asyncio.run(mcp_both())
        assert ev_http == ev_mcp
        assert hl_http == hl_mcp
        assert ev_http["events"] == []
        assert ev_http["collector"]["status"] == "available"
        assert ev_http["collector"]["available"] is True
        assert ev_http["collector"]["fresh"] is True
        assert ev_http["collector"]["empty_state"] == "valid_empty"
        assert ev_http["collector"]["reason"] is None

        # 3. Non-empty delivery + filter returning 0 events is also valid_empty
        manifest = make_manifest(tmp_path, "first")
        adapter = tmp_path / "adapter.db"
        calibration.build_index(manifest, adapter, Contract())
        delivery.capture_shadow_index(capture, adapter, Contract())
        assert delivery.deliver(capture, index, Contract()) == 2
        filtered_http = json.loads(
            get(url + "/collical/events", {"slug": "no_such_slug"})
        )
        filtered_mcp = asyncio.run(mcp_both({"slug": "no_such_slug"}))[0]
        assert filtered_http == filtered_mcp
        assert filtered_http["events"] == []
        assert filtered_http["collector"]["available"] is True
        assert filtered_http["collector"]["empty_state"] == "valid_empty"

        # 4. Explicit collector outage marks unavailable while keeping committed rows
        delivery.mark_collector_unavailable(index, "source_db_locked")
        ev_http = json.loads(get(url + "/collical/events"))
        hl_http = json.loads(get(url + "/collical/health"))
        ev_mcp, hl_mcp = asyncio.run(mcp_both())
        assert ev_http == ev_mcp
        assert hl_http == hl_mcp
        assert len(ev_http["events"]) == 2
        assert ev_http["collector"]["status"] == "unavailable"
        assert ev_http["collector"]["available"] is False
        assert ev_http["collector"]["empty_state"] == "unavailable"
        assert ev_http["collector"]["reason"] == "source_db_locked"

        # 5. Recovery restores available + non_empty; staleness flips to stale
        assert delivery.deliver(capture, index, Contract()) == 0
        recovered = json.loads(get(url + "/collical/health"))
        assert recovered["collector"]["available"] is True
        assert recovered["collector"]["fresh"] is True
        stale_now = datetime.now(UTC) + timedelta(seconds=600)
        stale_health = ReadIndex(index, stale_after_seconds=300.0).health(now=stale_now)
        assert stale_health["collector"]["status"] == "stale"
        assert stale_health["collector"]["available"] is False
        assert stale_health["collector"]["fresh"] is False
        assert stale_health["collector"]["empty_state"] == "unavailable"
        assert stale_health["collector"]["reason"] == "collector_stale"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_http_and_mcp_server_restart_outage_and_catchup(tmp_path, monkeypatch):
    capture, index = tmp_path / "capture.db", tmp_path / "index.db"
    delivery.initialize(capture, "capture")
    delivery.initialize(index, "index")
    manifest = make_manifest(tmp_path, "first")
    adapter = tmp_path / "adapter.db"
    calibration.build_index(manifest, adapter, Contract())
    delivery.capture_shadow_index(capture, adapter, Contract())
    delivery.deliver(capture, index, Contract())
    hub = hub_module()

    async def mcp_query():
        async with Client(hub.mcp) as client:
            ev = (await client.call_tool("query_collical_shadow", {})).data
            hl = (await client.call_tool("get_collical_shadow_health", {})).data
            return ev, hl

    server1 = ShadowReadServer(("127.0.0.1", 0), index)
    thread1 = threading.Thread(target=server1.serve_forever, daemon=True)
    thread1.start()
    port = server1.server_port
    url = f"http://127.0.0.1:{port}"
    monkeypatch.setenv("COLLICAL_SHADOW_READ_URL", url)
    try:
        ev1, hl1 = asyncio.run(mcp_query())
        assert len(ev1["events"]) == 2
        assert hl1["collector"]["available"] is True
    finally:
        server1.shutdown()
        server1.server_close()
        thread1.join()

    # Shared availability dependency: while Library HTTP is down, MCP fails closed
    ev_down, hl_down = asyncio.run(mcp_query())
    assert ev_down == {"error": "shadow_reader_unavailable"}
    assert hl_down["collector"]["available"] is False

    # Ingest new events while HTTP reader is stopped
    late = make_manifest(tmp_path, "late")
    late_adapter = tmp_path / "late.db"
    calibration.build_index(late, late_adapter, Contract())
    delivery.capture_shadow_index(capture, late_adapter, Contract())
    delivery.deliver(capture, index, Contract())

    # Restart Library HTTP on the same index and port; both HTTP and MCP catch up
    server2 = ShadowReadServer(("127.0.0.1", port), index)
    thread2 = threading.Thread(target=server2.serve_forever, daemon=True)
    thread2.start()
    try:
        http_after = json.loads(get(url + "/collical/events"))
        ev2, hl2 = asyncio.run(mcp_query())
        assert ev2 == http_after
        assert len(ev2["events"]) == 4
        assert hl2["collector"]["available"] is True
        assert hl2["collector"]["committed_events"] == 4
        assert hl2["collector"]["high_water_seq"] == ev2["high_water_seq"] == 4
    finally:
        server2.shutdown()
        server2.server_close()
        thread2.join()


def test_browser_ui_opt_in_sse_410_recovery_zero_reflow_and_no_raw_file_reads(
    tmp_path,
):
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    capture, index = tmp_path / "capture.db", tmp_path / "index.db"
    delivery.initialize(capture, "capture")
    delivery.initialize(index, "index")

    # Disabled by default: /collical/ui returns 404
    default_server = ShadowReadServer(("127.0.0.1", 0), index)
    default_thread = threading.Thread(target=default_server.serve_forever, daemon=True)
    default_thread.start()
    try:
        status, _, _ = http_status(
            f"http://127.0.0.1:{default_server.server_port}/collical/ui"
        )
        assert status == 404
    finally:
        default_server.shutdown()
        default_server.server_close()
        default_thread.join()

    # Opt-in browser UI on unsynced index -> Unavailable state
    server = ShadowReadServer(("127.0.0.1", 0), index, enable_browser_ui=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    requests_seen: list[str] = []
    page_errors: list[str] = []

    try:
        ui_status, ui_headers, _ = http_status(url + "/collical/ui")
        assert ui_status == 200
        assert "default-src 'self'" in ui_headers.get("Content-Security-Policy", "")
        assert ui_headers.get("X-Frame-Options") == "DENY"

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 640, "height": 640})
            page.on("request", lambda req: requests_seen.append(req.url))
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            # Unsynced index -> Unavailable (not Valid Empty)
            page.goto(url + "/collical/ui", wait_until="domcontentloaded")
            page.wait_for_function(
                "() => document.querySelector('[data-col-collector-pill=\"1\"]')"
                ".textContent === 'Unavailable'"
            )

            # Empty sync -> Valid Empty
            delivery.deliver(capture, index, Contract())
            page.click('[data-col-refresh="1"]')
            page.wait_for_function(
                "() => document.querySelector('[data-col-collector-pill=\"1\"]')"
                ".textContent === 'Valid Empty'"
            )

            # Load initial 2 calibration events
            manifest = make_manifest(tmp_path, "first")
            adapter = tmp_path / "adapter.db"
            calibration.build_index(manifest, adapter, Contract())
            delivery.capture_shadow_index(capture, adapter, Contract())
            delivery.deliver(capture, index, Contract())
            page.click('[data-col-refresh="1"]')
            page.wait_for_function(
                "() => document.querySelector('[data-col-counter=\"1\"]')"
                ".textContent === '2 events'"
            )

            # Measure baseline geometry and CSS scoping / legibility floor
            metrics = page.evaluate(
                """() => {
                  const card = document.querySelector('[data-col-card="1"]');
                  const down = document.querySelector('[data-col-downstream="1"]');
                  const badClasses = [];
                  const smallFonts = [];
                  let usesInter = false;
                  for (const el of card.querySelectorAll('*')) {
                    for (const cls of el.classList) {
                      if (!cls.startsWith('chr-col-')) badClasses.push(cls);
                    }
                    const style = getComputedStyle(el);
                    if (style.fontFamily.toLowerCase().includes('inter')) usesInter = true;
                    const px = parseFloat(style.fontSize);
                    if (el.textContent.trim() && px < 11) smallFonts.push([el.tagName, px]);
                  }
                  return {
                    cardHeight: card.getBoundingClientRect().height,
                    downstreamTop: down.getBoundingClientRect().top,
                    badClasses,
                    smallFonts,
                    usesInter,
                  };
                }"""
            )
            assert metrics["cardHeight"] == 408
            assert metrics["badClasses"] == []
            assert metrics["smallFonts"] == []
            assert metrics["usesInter"] is False
            baseline_top = metrics["downstreamTop"]

            # Tab switch holds Δy = 0px
            page.click('[data-col-tab="health"]')
            assert (
                page.evaluate(
                    "() => document.querySelector('[data-col-downstream=\"1\"]')"
                    ".getBoundingClientRect().top"
                )
                == baseline_top
            )
            page.click('[data-col-tab="stream"]')
            assert (
                page.evaluate(
                    "() => document.querySelector('[data-col-downstream=\"1\"]')"
                    ".getBoundingClientRect().top"
                )
                == baseline_top
            )

            # Live SSE ingestion of 105 events across 2 batches (100 + 5)
            snapshot = json.loads(get(url + "/collical/events"))
            template = snapshot["events"][0]
            batch_events = []
            for idx in range(105):
                ev = json.loads(json.dumps(template))
                ev["event_id"] = f"browser-late-{idx:03d}"
                batch_events.append(ev)
            delivery.capture_batch(capture, batch_events, Contract())
            delivery.deliver(capture, index, Contract())
            page.wait_for_function(
                "() => document.querySelector('[data-col-counter=\"1\"]')"
                ".textContent === '107 events'",
                timeout=10000,
            )
            assert (
                page.evaluate(
                    "() => document.querySelector('[data-col-downstream=\"1\"]')"
                    ".getBoundingClientRect().top"
                )
                == baseline_top
            )

            # Force generation expiry -> SSE receives 410, shows explicit recovery UI
            with closing(sqlite3.connect(index)) as con:
                con.execute("UPDATE read_generation SET generation='replacement'")
                con.commit()
            page.wait_for_function(
                "() => document.querySelector('[data-col-collector-pill=\"1\"]')"
                ".textContent === '410 Expired'",
                timeout=10000,
            )
            assert page.is_visible('[data-col-recover="1"]')
            assert (
                page.evaluate(
                    "() => document.querySelector('[data-col-downstream=\"1\"]')"
                    ".getBoundingClientRect().top"
                )
                == baseline_top
            )

            # Deliver 1 more event and click Start New Snapshot -> deduplicates and catches up
            extra = json.loads(json.dumps(template))
            extra["event_id"] = "browser-after-410"
            delivery.capture_batch(capture, [extra], Contract())
            delivery.deliver(capture, index, Contract())
            page.click('[data-col-recover="1"]')
            page.wait_for_function(
                "() => document.querySelector('[data-col-counter=\"1\"]')"
                ".textContent === '108 events' && "
                "document.querySelector('[data-col-collector-pill=\"1\"]')"
                ".textContent === 'Live SSE'",
                timeout=10000,
            )
            assert not page.is_visible('[data-col-recover="1"]')
            dedup_text = page.text_content('[data-col-dedup-stat="1"]')
            assert int(dedup_text.split()[0]) >= 107

            screenshot_dir = Path(
                r"D:\.115_Chromatic_Reference_Studio\.scratch\collical-reconciliation-20261129"
            )
            if screenshot_dir.is_dir():
                page.screenshot(path=str(screenshot_dir / "collical-shadow-ui.png"))
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()

    assert page_errors == []
    assert requests_seen
    assert all(req.startswith(url + "/collical/") for req in requests_seen)
    assert not any(
        req.startswith("file:") or ".db" in req for req in requests_seen
    )
