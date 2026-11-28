# Chromatic_Reference_Studio — Agent Constitution

Standalone studio surface (`D:\.115_Chromatic_Reference_Studio`) for the `:8199` Depth Tagger, Act-Depth Review, and Reference Library curation/triage/audit suite extracted from `D:\.110_Chromatic_Nodes`.

## Scope & Sibling Boundary

- **This repo (`Chromatic_Reference_Studio`):** Write-side curation of the reference library (`reference_library.db`), `:8199` bulk insertion & depth tagger UI, act-depth review UI, and CPU triage/audit tooling.
- **Sibling node pack (`D:\.110_Chromatic_Nodes`):** Comfy Registry-clean ComfyUI V3 node pack consuming reference library data read-only. Keep `CANONICAL_ACTS` and the `reference_library.db` schema single-sourced across the boundary.

## Hard Engineering & Data Rules

- **CPU-First Gatekeeping:** File hashing (`SHA256`, `dHash <= 5`), framing checks, and Laplacian sharpness gates (`> 250`) run on CPU before any GPU or VLM calls. Check `Chromatic_Router` (`E:\.000_Repos\Chromatic_Router`) before loading ComfyUI or VLM workloads.
- **Confidence & Abstention:** Every metric emits `(value, confidence, reliable, source)` where `confidence` is `high | medium | low | abstained` (`abstained` requires `value: null`, `reliable: false`).
- **Path Safety & Loopback:** Guard all relative filesystem paths against traversal (`validate_relative_path`) and restrict write endpoints on `:8199` to loopback clients (`is_loopback_remote`).
- **Mandatory Provenance Header:** Every profile update, audit record, or architectural decision record must include `written_by`, `source_evidence`, `confidence_tier` (`locked_human | verified_cpu | vlm_audited | draft_llm`), and `supersedes_id`.

## Agent skills

### Issue tracker

Issues and specs live in GitHub Issues (`kas1987/Chromatic_Reference_Studio`) via `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Five canonical triage labels (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context layout (`GLOSSARY.md` + `docs/adr/` at repo root, created lazily by `/domain-modeling`). See `docs/agents/domain.md`.
