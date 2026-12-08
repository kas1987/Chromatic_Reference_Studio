"""Opt-in Quiet Rig browser SSE viewer assets for Collical shadow reads."""

from __future__ import annotations

UI_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Collical Shadow</title>
  <link rel="stylesheet" href="/collical/ui/styles.css">
  <script src="/collical/ui/app.js" defer></script>
</head>
<body class="chr-col-page">
  <main class="chr-col-stage">
    <section class="chr-col-card" data-col-card="1" aria-label="Collical shadow stream">
      <header class="chr-col-header">
        <div class="chr-col-header-left">
          <h1 class="chr-col-title">Collical Shadow</h1>
          <span class="chr-col-pill chr-col-pill-warn" data-col-collector-pill="1">Connecting</span>
        </div>
        <div class="chr-col-header-actions">
          <span class="chr-col-counter" data-col-counter="1">0 events</span>
          <button
            type="button"
            class="chr-col-icon-btn"
            data-col-refresh="1"
            aria-label="Reload snapshot"
            title="Reload snapshot"
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                 stroke-width="1.5" stroke-linecap="round"
                 stroke-linejoin="round" aria-hidden="true">
              <path d="M21 12a9 9 0 1 1-2.64-6.36" />
              <polyline points="21 3 21 9 15 9" />
            </svg>
          </button>
        </div>
      </header>

      <div class="chr-col-toolbar">
        <nav class="chr-col-tabs" role="tablist" aria-label="Shadow stream views">
          <button
            type="button"
            class="chr-col-tab chr-col-is-active"
            role="tab"
            aria-selected="true"
            data-col-tab="stream"
          >Stream</button>
          <button
            type="button"
            class="chr-col-tab"
            role="tab"
            aria-selected="false"
            data-col-tab="health"
          >Health &amp; Revisions</button>
        </nav>
        <label class="chr-col-toggle">
          <input type="checkbox" class="chr-col-checkbox" data-col-auto-recover="1">
          <span>Auto 410</span>
        </label>
      </div>

      <div class="chr-col-status-bar" data-col-status-bar="1" aria-live="polite">
        <span class="chr-col-status-text" data-col-status-text="1">Initializing loopback read</span>
        <button
          type="button"
          class="chr-col-btn chr-col-btn-accent chr-col-is-hidden"
          data-col-recover="1"
        >Start New Snapshot</button>
        <button
          type="button"
          class="chr-col-btn chr-col-is-hidden"
          data-col-reconnect="1"
        >Reconnect</button>
      </div>

      <div class="chr-col-viewport">
        <section
          class="chr-col-pane chr-col-is-active"
          data-col-pane="stream"
          aria-label="Event stream"
        >
          <div class="chr-col-feed" data-col-feed="1"></div>
        </section>
        <section
          class="chr-col-pane"
          data-col-pane="health"
          aria-label="Collector health and revisions"
        >
          <div class="chr-col-meta-grid" data-col-health-body="1"></div>
        </section>
      </div>
    </section>

    <footer class="chr-col-downstream" data-col-downstream="1">
      <span class="chr-col-downstream-label">Loopback read-only shadow · no raw file reads</span>
      <span class="chr-col-mono" data-col-dedup-stat="1">0 deduped</span>
    </footer>
  </main>
</body>
</html>
"""

UI_CSS = """:root {
  color-scheme: dark;
}
.chr-col-page {
  margin: 0;
  min-height: 100vh;
  background: #111318;
  color: #eef1f7;
  font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
  font-size: 12px;
  line-height: 1.4;
  display: grid;
  place-items: start center;
  padding: 20px;
  box-sizing: border-box;
}
.chr-col-stage {
  width: 440px;
  max-width: 100%;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.chr-col-card {
  height: 408px;
  box-sizing: border-box;
  border-radius: 10px;
  border: 1px solid rgba(255, 255, 255, 0.09);
  background: #111318;
  color: #eef1f7;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}
.chr-col-header {
  height: 36px;
  flex: 0 0 36px;
  padding: 0 10px;
  background: #181b22;
  border-bottom: 1px solid rgba(255, 255, 255, 0.09);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.chr-col-header-left,
.chr-col-header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.chr-col-title {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  line-height: 1.3;
  color: #eef1f7;
  white-space: nowrap;
}
.chr-col-counter {
  font-size: 11px;
  font-weight: 600;
  color: #9aa4b8;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.chr-col-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  line-height: 1.35;
  letter-spacing: 0.02em;
  border: 1px solid rgba(255, 255, 255, 0.09);
  background: #20242e;
  color: #9aa4b8;
  white-space: nowrap;
}
.chr-col-pill-ok {
  color: #34d399;
  border-color: rgba(52, 211, 153, 0.35);
  background: rgba(52, 211, 153, 0.12);
}
.chr-col-pill-warn {
  color: #f59e0b;
  border-color: rgba(245, 158, 11, 0.4);
  background: rgba(245, 158, 11, 0.14);
}
.chr-col-pill-err {
  color: #fecaca;
  border-color: #ef4444;
  background: rgba(239, 68, 68, 0.16);
}
.chr-col-icon-btn {
  width: 26px;
  height: 26px;
  padding: 0;
  display: inline-grid;
  place-items: center;
  border-radius: 6px;
  border: 1px solid rgba(255, 255, 255, 0.09);
  background: #20242e;
  color: #eef1f7;
  cursor: pointer;
  transition: background-color 160ms ease-out, border-color 160ms ease-out;
}
.chr-col-icon-btn:hover {
  background: #262b37;
  border-color: rgba(255, 255, 255, 0.18);
}
.chr-col-icon-btn:focus-visible,
.chr-col-btn:focus-visible,
.chr-col-tab:focus-visible {
  outline: 2px solid #38bdf8;
  outline-offset: 1px;
}
.chr-col-toolbar {
  height: 36px;
  flex: 0 0 36px;
  padding: 0 10px;
  background: #181b22;
  border-bottom: 1px solid rgba(255, 255, 255, 0.09);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.chr-col-tabs {
  display: flex;
  align-items: center;
  gap: 6px;
}
.chr-col-tab {
  padding: 4px 10px;
  border-radius: 6px;
  border: 1px solid rgba(255, 255, 255, 0.09);
  background: transparent;
  color: #9aa4b8;
  font-family: inherit;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 160ms ease-out, border-color 160ms ease-out;
}
.chr-col-tab.chr-col-is-active {
  background: #20242e;
  border-color: #38bdf8;
  color: #eef1f7;
}
.chr-col-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  font-weight: 600;
  color: #9aa4b8;
  cursor: pointer;
  white-space: nowrap;
}
.chr-col-checkbox {
  accent-color: #38bdf8;
  margin: 0;
}
.chr-col-status-bar {
  height: 38px;
  flex: 0 0 38px;
  padding: 0 10px;
  background: #14171e;
  border-bottom: 1px solid rgba(255, 255, 255, 0.09);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  overflow: hidden;
}
.chr-col-status-text {
  font-size: 11px;
  color: #9aa4b8;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  font-variant-numeric: tabular-nums;
}
.chr-col-status-bar.chr-col-is-err .chr-col-status-text {
  color: #fecaca;
}
.chr-col-btn {
  flex: 0 0 auto;
  padding: 4px 10px;
  border-radius: 6px;
  border: 1px solid rgba(255, 255, 255, 0.09);
  background: #20242e;
  color: #eef1f7;
  font-family: inherit;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}
.chr-col-btn:hover {
  background: #262b37;
  border-color: rgba(255, 255, 255, 0.18);
}
.chr-col-btn-accent {
  border-color: #38bdf8;
  color: #38bdf8;
}
.chr-col-is-hidden {
  display: none;
}
.chr-col-viewport {
  height: 298px;
  flex: 0 0 298px;
  overflow-y: auto;
  padding: 10px;
  box-sizing: border-box;
  scrollbar-width: thin;
  scrollbar-color: #262b37 #111318;
}
.chr-col-pane {
  display: none;
}
.chr-col-pane.chr-col-is-active {
  display: block;
}
.chr-col-feed {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.chr-col-row {
  padding: 7px 9px;
  border-radius: 6px;
  border: 1px solid rgba(255, 255, 255, 0.09);
  background: #181b22;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.chr-col-row-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 11px;
}
.chr-col-row-stage {
  font-weight: 600;
  color: #eef1f7;
}
.chr-col-row-meta {
  font-size: 11px;
  color: #9aa4b8;
  font-variant-numeric: tabular-nums;
}
.chr-col-mono {
  font-family: ui-monospace, Cascadia Mono, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11px;
  color: #9aa4b8;
  font-variant-numeric: tabular-nums;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.chr-col-empty {
  padding: 16px;
  border-radius: 6px;
  border: 1px solid rgba(255, 255, 255, 0.09);
  background: #181b22;
  color: #9aa4b8;
  font-size: 11px;
}
.chr-col-meta-grid {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.chr-col-meta-item {
  padding: 7px 9px;
  border-radius: 6px;
  border: 1px solid rgba(255, 255, 255, 0.09);
  background: #181b22;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  font-size: 11px;
}
.chr-col-meta-key {
  color: #9aa4b8;
  font-weight: 600;
}
.chr-col-downstream {
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid rgba(255, 255, 255, 0.09);
  background: #181b22;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 11px;
}
.chr-col-downstream-label {
  color: #9aa4b8;
}
"""

UI_JS = """"use strict";

(() => {
  const state = {
    events: new Map(),
    duplicatesSuppressed: 0,
    streamCursor: null,
    lastEventId: null,
    generation: null,
    highWaterSeq: 0,
    collector: null,
    sourceRevisions: [],
    sseState: "idle",
    activeTab: "stream",
    es: null,
    probing: false,
  };

  const els = {
    pill: document.querySelector('[data-col-collector-pill="1"]'),
    counter: document.querySelector('[data-col-counter="1"]'),
    statusBar: document.querySelector('[data-col-status-bar="1"]'),
    statusText: document.querySelector('[data-col-status-text="1"]'),
    recoverBtn: document.querySelector('[data-col-recover="1"]'),
    reconnectBtn: document.querySelector('[data-col-reconnect="1"]'),
    refreshBtn: document.querySelector('[data-col-refresh="1"]'),
    autoRecover: document.querySelector('[data-col-auto-recover="1"]'),
    feed: document.querySelector('[data-col-feed="1"]'),
    healthBody: document.querySelector('[data-col-health-body="1"]'),
    dedupStat: document.querySelector('[data-col-dedup-stat="1"]'),
  };

  function closeStream() {
    if (state.es) {
      state.es.close();
      state.es = null;
    }
  }

  function makeEl(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function addEvents(list) {
    if (!Array.isArray(list)) return;
    for (const ev of list) {
      if (!ev || typeof ev.event_id !== "string") continue;
      if (state.events.has(ev.event_id)) {
        state.duplicatesSuppressed += 1;
      } else {
        state.events.set(ev.event_id, ev);
      }
    }
  }

  function render() {
    const collector = state.collector;
    const count = state.events.size;
    els.counter.textContent = `${count} event${count === 1 ? "" : "s"}`;
    els.dedupStat.textContent = `${state.duplicatesSuppressed} deduped`;

    let pillText = "Connecting";
    let pillTone = "chr-col-pill-warn";
    if (state.sseState === "cursor_expired") {
      pillText = "410 Expired";
      pillTone = "chr-col-pill-err";
    } else if (state.sseState === "unavailable" || !collector) {
      pillText = "Unavailable";
      pillTone = "chr-col-pill-err";
    } else if (!collector.available) {
      pillText = collector.status === "stale" ? "Stale" : "Unavailable";
      pillTone = "chr-col-pill-err";
    } else if (collector.empty_state === "valid_empty" && count === 0) {
      pillText = "Valid Empty";
      pillTone = "chr-col-pill-ok";
    } else if (state.sseState === "connected") {
      pillText = "Live SSE";
      pillTone = "chr-col-pill-ok";
    } else {
      pillText = "Snapshot";
      pillTone = "chr-col-pill-ok";
    }
    els.pill.className = `chr-col-pill ${pillTone}`;
    els.pill.textContent = pillText;

    const isExpired = state.sseState === "cursor_expired";
    const isDown = state.sseState === "unavailable";
    els.statusBar.classList.toggle("chr-col-is-err", isExpired || isDown);
    els.recoverBtn.classList.toggle("chr-col-is-hidden", !isExpired);
    els.reconnectBtn.classList.toggle("chr-col-is-hidden", !isDown);

    if (isExpired) {
      els.statusText.textContent = "Cursor expired (410) — start_new_snapshot";
    } else if (isDown) {
      const reason = collector?.reason || "stream_unavailable";
      els.statusText.textContent = `Reader unavailable (${reason})`;
    } else if (collector && !collector.available) {
      const why = collector.reason || "unavailable";
      els.statusText.textContent = `Collector ${collector.status}: ${why}`;
    } else if (collector && collector.empty_state === "valid_empty" && count === 0) {
      els.statusText.textContent = `Valid empty · hw ${state.highWaterSeq}`;
    } else {
      const genShort = (state.generation || "").slice(0, 8);
      els.statusText.textContent = `hw ${state.highWaterSeq} · gen ${genShort}`;
    }

    const ordered = Array.from(state.events.values()).reverse().slice(0, 40);
    if (!ordered.length) {
      const msg =
        collector && !collector.available
          ? `Collector unavailable: ${collector.reason || "not synced"}`
          : "Valid empty snapshot (0 events in scope).";
      els.feed.replaceChildren(makeEl("div", "chr-col-empty", msg));
    } else {
      const nodes = ordered.map((ev) => {
        const row = makeEl("article", "chr-col-row");
        const head = makeEl("div", "chr-col-row-head");
        head.append(
          makeEl("span", "chr-col-row-stage", `${ev.producer || "?"} · ${ev.stage || "?"}`),
          makeEl("span", "chr-col-row-meta", ev.slug || ev.run_id || "global")
        );
        const metricNames = Object.keys(ev.metrics || {}).join(", ");
        row.append(
          head,
          makeEl("div", "chr-col-mono", ev.event_id),
          makeEl("div", "chr-col-row-meta", metricNames || "no metrics")
        );
        return row;
      });
      els.feed.replaceChildren(...nodes);
    }

    const availPair = collector ? `${collector.available} / ${collector.fresh}` : "false / false";
    const healthRows = [
      ["Status", collector ? `${collector.status} (${collector.empty_state})` : "unavailable"],
      ["Available / Fresh", availPair],
      ["Reason", collector?.reason || "none"],
      ["High Water Seq", String(state.highWaterSeq)],
      ["Generation", state.generation || "none"],
      ["Last Sync UTC", collector?.last_sync_utc || "never"],
      ["Revisions", String(state.sourceRevisions.length)],
    ];
    const metaNodes = healthRows.map(([k, v]) => {
      const item = makeEl("div", "chr-col-meta-item");
      item.append(makeEl("span", "chr-col-meta-key", k), makeEl("span", "chr-col-mono", v));
      return item;
    });
    els.healthBody.replaceChildren(...metaNodes);
  }

  async function probeStreamFailure() {
    if (state.probing) return;
    state.probing = true;
    try {
      const cursor = state.lastEventId || state.streamCursor;
      if (!cursor) {
        state.sseState = "cursor_expired";
        render();
        return;
      }
      const headers = state.lastEventId ? { "Last-Event-ID": state.lastEventId } : {};
      const resp = await fetch(`/collical/events/stream?cursor=${encodeURIComponent(cursor)}`, {
        headers,
        cache: "no-store",
      });
      if (resp.status === 410) {
        state.streamCursor = null;
        state.lastEventId = null;
        state.sseState = "cursor_expired";
        render();
        if (els.autoRecover.checked) {
          await startNewSnapshot();
        }
        return;
      }
      const body = await resp.json().catch(() => ({}));
      if (body.collector) state.collector = body.collector;
      state.sseState = "unavailable";
      render();
    } catch {
      state.sseState = "unavailable";
      render();
    } finally {
      state.probing = false;
    }
  }

  function connectStream() {
    closeStream();
    const activeCursor = state.lastEventId || state.streamCursor;
    if (!activeCursor) return;
    const url = `/collical/events/stream?cursor=${encodeURIComponent(activeCursor)}`;
    const es = new EventSource(url);
    state.es = es;
    state.sseState = "connected";
    render();

    es.onmessage = (msg) => {
      if (msg.lastEventId) {
        state.lastEventId = msg.lastEventId;
      }
      try {
        const parsed = JSON.parse(msg.data);
        addEvents([parsed]);
        state.highWaterSeq += 1;
        if (state.collector) {
          state.collector = {
            ...state.collector,
            empty_state: state.events.size > 0 ? "non_empty" : state.collector.empty_state,
          };
        }
      } catch {
        // Ignore malformed frame
      }
      render();
    };

    es.onerror = () => {
      if (es.readyState === EventSource.CLOSED) {
        closeStream();
        probeStreamFailure();
      }
    };
  }

  async function startNewSnapshot() {
    closeStream();
    state.streamCursor = null;
    state.lastEventId = null;
    state.sseState = "loading";
    render();
    try {
      let cursor = null;
      let firstStreamCursor = null;
      let latestPage = null;
      while (true) {
        const params = new URLSearchParams({ limit: "100" });
        if (cursor) params.set("cursor", cursor);
        const resp = await fetch(`/collical/events?${params.toString()}`, { cache: "no-store" });
        const payload = await resp.json().catch(() => ({}));
        if (resp.status === 410) {
          state.sseState = "cursor_expired";
          render();
          return;
        }
        if (!resp.ok) {
          if (payload.collector) state.collector = payload.collector;
          state.sseState = "unavailable";
          render();
          return;
        }
        latestPage = payload;
        addEvents(payload.events);
        if (!firstStreamCursor && payload.stream_cursor) {
          firstStreamCursor = payload.stream_cursor;
        }
        if (!payload.next_cursor) break;
        cursor = payload.next_cursor;
      }
      if (latestPage) {
        state.streamCursor = firstStreamCursor || latestPage.stream_cursor;
        state.highWaterSeq = latestPage.high_water_seq ?? state.highWaterSeq;
        state.generation = latestPage.generation || state.generation;
        state.collector = latestPage.collector || state.collector;
        state.sourceRevisions = latestPage.source_revisions || [];
      }
      connectStream();
    } catch {
      state.sseState = "unavailable";
      render();
    }
  }

  for (const tabBtn of document.querySelectorAll("[data-col-tab]")) {
    tabBtn.addEventListener("click", () => {
      state.activeTab = tabBtn.dataset.colTab || "stream";
      for (const btn of document.querySelectorAll("[data-col-tab]")) {
        const active = btn.dataset.colTab === state.activeTab;
        btn.classList.toggle("chr-col-is-active", active);
        btn.setAttribute("aria-selected", String(active));
      }
      for (const pane of document.querySelectorAll("[data-col-pane]")) {
        pane.classList.toggle("chr-col-is-active", pane.dataset.colPane === state.activeTab);
      }
    });
  }

  els.refreshBtn.addEventListener("click", () => {
    startNewSnapshot();
  });
  els.recoverBtn.addEventListener("click", () => {
    startNewSnapshot();
  });
  els.reconnectBtn.addEventListener("click", () => {
    if (state.streamCursor) {
      connectStream();
    } else {
      startNewSnapshot();
    }
  });

  startNewSnapshot();
})();
"""
