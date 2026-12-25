# Chromatic_Reference_Studio — Agent Constitution

- **Surface:** `D:\.115_Chromatic_Reference_Studio` (`:8199` Depth Tagger, Act-Depth Review, Reference Library curation/triage). D:\ stack: [`D:\.000_CUI\docs\AGENT_SURFACE.md`](../.000_CUI/docs/AGENT_SURFACE.md); GPU mutex: `E:\.000_Repos\Chromatic_Router`.
- **Boundary (`ADR-0001`/`0002`):** Exclusive read/write owner of `reference_library.db`, `canonical_acts.json`, and `:8199` curation UIs. Sibling `D:\.110_Chromatic_Nodes` is read-only (`?mode=ro`, zero pip dep); keep 7 `CANONICAL_ACTS` single-sourced across both. Never import ComfyUI modules or register Comfy nodes in `src/reference_studio/`.

## Hard Rules

- **CPU-First & Mutex:** `SHA256`/`dHash <= 5`, framing, and Laplacian sharpness (`>= 250.0`) run on CPU first; check `Chromatic_Router` before ComfyUI/VLM workloads.
- **Training Act Purity (`ADR-0014`/`0015`):** `CANONICAL_ACTS` = 7 frame-visible acts (`body_only`, `solo`, `oral`, `hands_and_feet`, `one_site_penetration`, `multi_insertion`, `fluid_result`). Training Act = Human Act on non-rejected/non-archived plates only; never promote Machine Act. Keep `insertion_site`, `cast_scale`, `fluid_presence`, `fluid_sources`/`fluid_amount` orthogonal.
- **Non-Destructive WAL & Safety:** Preserve `plate_depth_tags`, `plate_metadata_audit`, `archived_plates_log` (no `DROP TABLE`, unscoped `DELETE`, or `os.replace()` on `reference_library.db`). Use `validate_relative_path` and `is_loopback_remote` on `:8199` writes.
- **Confidence & Provenance:** Emit `(value, confidence, reliable, source)` (`high|medium|low|abstained`; `abstained` = `null`/`False`). Include `written_by`, `source_evidence`, `confidence_tier`, `supersedes_id` on profile/audit/ADR writes.
- **UI & CSS Governance (`DESIGN.md`):** Single-source CSS in `src/reference_studio/web/studio.src.css`; never add ad-hoc `<style>` blocks to `*.html`—rebuild via `npm run build:css` (`build-css.mjs` injects `<style data-app-css>`). Never modify `[LOCKED COMPONENT]` blocks in `studio.src.css` unless the user explicitly says `UNLOCK_UI`.

## Gated Hook Ladder & Workflow

- **Ladder:** `Prototype` (zero gates) → `Boundary Lock` (ADR in `docs/adr/` + sub-second `scripts/preflight.py`) → `Automated Gate` (`.githooks/pre-commit`: `preflight.py` + `ruff check`; `.githooks/pre-push`: `preflight.py` + contract tests; enable via `git config core.hooksPath .githooks`).
- **Issues / Docs / Flow:** `gh` CLI on `kas1987/Chromatic_Reference_Studio` (`docs/agents/{issue-tracker,triage-labels,domain,engineering-workflow}.md`, `GLOSSARY.md`).


## Cross-Repo & D:\ Stack Contract

- **Master Matrix:** [`D:\.000_Studio_Brain\10-Repos\Cross_Repo_Contracts.md`](file:///D:/.000_Studio_Brain/10-Repos/Cross_Repo_Contracts.md) (Tier 1 repo code/ADRs win on conflict; mark stale notes `status: stale`).
- **D:\ Stack & Mutex:** [`C:\Users\kas41\docs\D_STACK_AGENT_SURFACE.md`](file:///C:/Users/kas41/docs/D_STACK_AGENT_SURFACE.md) — run `python -m chromatic_router status` before ComfyUI (`:8188`), LM Studio, or Ollama workloads.
- **Parallel Agents:** Main checkout = Cursor; parallel/headless work = sibling `.wt/<repo>/<name>` worktree; handoffs → `D:\.000_Studio_Brain\00-Inbox\`.
- **This Repo's Boundary:** Sole R/W owner of `D:\.116_Ref_Media\reference_library.db`, `canonical_acts.json`, and `:8199`; never import ComfyUI modules.
- **Watermark catalog:** Studio templates and shoot consistency live in `D:\.000_CUI\.80_DBs\watermarks\watermark_catalog.db`. Scan `D:\.116_Ref_Media\shoots` with Atlas `scripts/watermark_readiness.py catalog-scan`. Do not store that catalog in `reference_library.db`. Notes: `D:\.000_CUI\docs\WATERMARK_CATALOG.md`.
