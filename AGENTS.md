# Chromatic_Reference_Studio — Agent Constitution

Standalone studio surface (`D:\.115_Chromatic_Reference_Studio`) for the `:8199` Depth Tagger, Act-Depth Review, and Reference Library curation/triage/audit suite extracted from `D:\.110_Chromatic_Nodes`.

## Scope & Sibling Boundary

- **This repo (`Chromatic_Reference_Studio`):** Exclusive read/write owner of the reference library (`reference_library.db` schema, WAL migrations, and writes), `canonical_acts.json` curation, `:8199` bulk insertion & depth tagger UI, act-depth review UI, and CPU triage/audit tooling (`ADR-0001`).
- **Sibling node pack (`D:\.110_Chromatic_Nodes`):** Comfy Registry-clean ComfyUI V3 node pack consuming `reference_library.db` strictly read-only (`?mode=ro` in `TaxonomyCatalog`, honoring Human `Training Act` labels and hiding `reject`/`archive`/`reject_bad` plates) with zero pip dependency on this repo. Keep `CANONICAL_ACTS` (7 acts) and `canonical_acts.json` single-sourced across both repos (`ADR-0002`).
- **Standalone Isolation:** Never import ComfyUI runtime modules (`comfy`, `comfy_api`, `folder_paths`) or register ComfyUI nodes (`NODE_CLASS_MAPPINGS`, `comfy_entrypoint`) inside `src/reference_studio/`.

## Hard Engineering & Data Rules

- **CPU-First Gatekeeping:** File hashing (`SHA256`, `dHash <= 5`), framing checks, and Laplacian sharpness gates (`>= 250.0`) run on CPU before any GPU or VLM calls. Check `Chromatic_Router` (`E:\.000_Repos\Chromatic_Router`) before loading ComfyUI or VLM workloads.
- **Training Act & 7-Act Purity (`Chromatic_Nodes` `ADR-0014` / `ADR-0015`):** `CANONICAL_ACTS` stays strictly 7 frame-visible acts (`body_only`, `solo`, `oral`, `hands_and_feet`, `one_site_penetration`, `multi_insertion`, `fluid_result`). A **Training Act** is strictly the **Human Act** on a non-rejected, non-archived plate; a **Machine Act** is evidence only and is never promoted to a Training Act. Keep `insertion_site`, `cast_scale`, `fluid_presence`, and `fluid_sources`/`fluid_amount` orthogonal.
- **Non-Destructive WAL Projection:** Projection rebuilds into `reference_library.db` must preserve human-review tables (`plate_depth_tags`, `plate_metadata_audit`, `archived_plates_log`). Never `DROP TABLE` or run unscoped `DELETE FROM` on those tables, and never overwrite `reference_library.db` via `os.replace()`.
- **Confidence & Abstention:** Every metric emits `(value, confidence, reliable, source)` where `confidence` is `high | medium | low | abstained` (`abstained` requires `value: null`, `reliable: false`).
- **Path Safety & Loopback:** Guard all relative filesystem paths against traversal (`validate_relative_path`) and restrict write endpoints on `:8199` to loopback clients (`is_loopback_remote`).
- **Mandatory Provenance Header:** Every profile update, audit record, or architectural decision record must include `written_by`, `source_evidence`, `confidence_tier` (`locked_human | verified_cpu | vlm_audited | draft_llm`), and `supersedes_id`.

## Gated Hook Ladder (Fast Iteration Without Drift)

Use the 3-stage ladder so prototyping stays fast while locked boundaries never regress:

1. **Stage 1 — Prototype (Zero gates):** Throwaway scripts, exploratory UI tweaks, and single-consumer experiments stay un-gated until a seam stabilizes.
2. **Stage 2 — Boundary Lock:** Once a rule crosses the sibling repo boundary, DB schema, or safety seam (or serves 2+ consumers), record an ADR in `docs/adr/` and add a sub-second check to `scripts/preflight.py`.
3. **Stage 3 — Automated Hooks (`.githooks/` + CI):**
   - Enable once per clone: `git config core.hooksPath .githooks` (disable with `git config --unset core.hooksPath`; bypass for an emergency WIP checkpoint on a feature branch with `git commit --no-verify`).
   - **`.githooks/pre-commit` (`< 2s`):** `scripts/preflight.py` + `ruff check` on staged `.py` files only.
   - **`.githooks/pre-push`:** `scripts/preflight.py` + contract tests (`test_preflight.py`, `test_canonical_acts_parity.py`, `test_reference_library_module.py`).

## Agent skills

### Issue tracker

Issues and specs live in GitHub Issues (`kas1987/Chromatic_Reference_Studio`) via `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Five canonical triage labels (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context layout (`GLOSSARY.md` + `docs/adr/` at repo root, created lazily by `/domain-modeling`). See `docs/agents/domain.md`.
