# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

- **Primary user:** Solo studio operator curating, depth-tagging, triaging, and auditing Reference Library plates locally on Windows (`127.0.0.1:8199`).
- **Downstream consumers:** Sibling ComfyUI V3 node pack (`D:\.110_Chromatic_Nodes`) reading `reference_library.db` strictly read-only (`?mode=ro` via `TaxonomyCatalog`) and syncing the shared 7-act `canonical_acts.json` contract.

## Product Purpose

`Chromatic_Reference_Studio` is the standalone reference library curation server and CLI toolkit extracted from `Chromatic_Nodes`. It owns the unified `:8199` Depth Tagger and Act-Depth Review web interface, `reference_library.db` writes and non-destructive WAL migrations, CPU plate triage/archival, and metadata/coverage audits. Success means operators can review, tag, and lock canonical Human `Training Act` plates safely without touching ComfyUI runtime code or losing human review history.

## Positioning

The **exclusive read/write authority for `reference_library.db` and `canonical_acts.json` curation** — cleanly decoupled from ComfyUI runtime imports (`comfy`, `comfy_api`, `folder_paths`) while guaranteeing downstream V3 node parity.

## Operating Context

- **Server surface:** Unified aiohttp loopback service on `127.0.0.1:8199` (`src/reference_studio/server.py`) serving Depth Tagger (`/`), Act-Depth Review APIs (`/api/act-depth/*`, with legacy review links redirected to the tagger), and coverage/audit APIs across `src/reference_studio/web/`.
- **Reference Library root:** Dedicated non-Git data root `D:\.116_Ref_Media` (`REFERENCE_LIBRARY_ROOT`, `ADR-0003`) holding `reference_library.db`, `index.json`, and curated reference plates/maps — decoupled from `D:\.122_Studio_Lib`.
- **Shared contracts:** `CANONICAL_ACTS` (7 frame-visible acts: `body_only`, `solo`, `oral`, `hands_and_feet`, `one_site_penetration`, `multi_insertion`, `fluid_result`) and `reference_library.db` (`plate_depth_tags`, `plate_metadata_audit`, `archived_plates_log`).
- **Verification workflow:** `scripts/preflight.py`, `ruff`, `pytest` (`test_preflight.py`, `test_canonical_acts_parity.py`, `test_reference_library_module.py`, `test_depth_tagger.py`), and `.githooks/` Stage-3 pre-commit/pre-push gates.

## Capabilities and Constraints

- **Standalone isolation:** Zero ComfyUI runtime imports or V1/V3 node registrations inside `src/reference_studio/`.
- **Human vs. Machine Act separation (`ADR-0014` / `ADR-0015`):** A **Training Act** is strictly the **Human Act** on a non-rejected, non-archived plate; **Machine Act** values remain evidence only and are never promoted automatically.
- **Non-destructive WAL persistence:** Projection rebuilds preserve `plate_depth_tags`, `plate_metadata_audit`, and `archived_plates_log`; never `DROP TABLE` or overwrite `reference_library.db` via `os.replace()`.
- **CPU-first & abstention contract:** `SHA256`, `dHash <= 5`, framing, and Laplacian sharpness (`>= 250.0`) run on CPU before GPU/VLM calls; abstained metrics emit `value: null, reliable: false`.
- **Loopback & path safety:** Guard all relative filesystem paths (`validate_relative_path`) and restrict write endpoints on `:8199` to loopback clients (`is_loopback_remote`).
- **Photo Studio is outside this ledger:** `D:\.120_Chromatic_Photo_Studio` does not read or write `reference_library.db` and does not use `:8199`.
- **Provenance & triage discipline:** Profile/audit/ADR writes carry `written_by`, `source_evidence`, `confidence_tier`, and `supersedes_id`; issues live in `kas1987/Chromatic_Reference_Studio`.

## Brand Commitments

- **Name & endpoints:** `Chromatic_Reference_Studio`, `:8199` Depth Tagger & Act-Depth Review (`/act-depth`).
- **Voice:** Precise, operator-focused curation terminology matching the orthogonal act/site/depth/quality vocabulary (`CANONICAL_ACTS`, `ACT_SITES`, `QUALITY_TIERS`, `REVIEW_STATUSES`).

## Evidence on Hand

- `AGENTS.md`, `README.md`, and `docs/agents/` — Ownership boundaries, `CANONICAL_ACTS` contract, issue/triage workflow, and Gated Hook Ladder.
- `src/reference_studio/` — Core library ledger, path guards, server routes, and web UI (`act_depth_review.html`, `depth_tagger_ui.html`, `profile_coverage.html`, `studio.css`).
- `tests/` and `scripts/preflight.py` — Contract, parity, and server test suites.
- **Absences not to fabricate:** No multi-tenant/remote hosting claims, no ComfyUI node-pack execution inside this repository, and no claim that Photo Studio consumes this library.

## Product Principles

1. **Human act owns training truth:** Machine classifications inform review but never overwrite or auto-promote to Human `Training Act`.
2. **Preserve human curation state:** Schema updates and WAL projections never drop or overwrite locked human review tables.
3. **Standalone & contract-locked:** Keep zero ComfyUI runtime coupling while enforcing single-sourced 7-act parity with `Chromatic_Nodes`.
4. **CPU gates before GPU cost:** Reject duplicates, unframed shots, and blurry plates on CPU before VLM or render steps.

## Accessibility & Inclusion

- **Contrast & legibility:** Review controls, act/depth selectors, and status tags on dark surfaces require clear contrast and readable functional typography.
- **Keyboard-friendly review:** Tagger and review workflows support keyboard-accessible selection and clear focus states.
