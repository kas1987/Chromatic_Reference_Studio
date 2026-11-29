# Chromatic_Reference_Studio

Standalone curation, depth-tagging, and review studio owning the studio's reference plate library and metadata ledger.

## Language

**Reference Library**:
The curated catalog of reference plates, masks, and metadata ledgers (`reference_library.db`) owned for writes exclusively by `Chromatic_Reference_Studio` and consumed strictly read-only (`?mode=ro`) by downstream consumers (`D:\.110_Chromatic_Nodes` `TaxonomyCatalog`).
_Avoid_: ref bucket, image dump, taxonomy DB

**Plate**:
A single curated reference image tracked in the Reference Library with provenance, quality tier, and optional depth or act tags.
_Avoid_: asset, sample, frame

**Canonical Act**:
One of the seven studio-wide act categories (`body_only`, `solo`, `oral`, `hands_and_feet`, `one_site_penetration`, `multi_insertion`, `fluid_result`) synchronized across repos via `canonical_acts.json` (`ADR-0002`).
_Avoid_: tag, career flag, loose bucket

**Machine Act**:
The act group ingest wrote on a plate (including album-level blanket stamps), retained as evidence after human review and never promoted to a Training Act.
_Avoid_: Training Act, ground-truth act

**Human Act**:
The Canonical Act assigned to one plate by a human reviewer; when present, it supersedes the Machine Act for that plate only.
_Avoid_: album act, inferred act

**Training Act**:
The Human Act on a reviewed plate that is neither a Rejected Plate nor an Archived Plate; read by `Chromatic_Nodes` `TaxonomyCatalog` to prevent album-title mis-bucketing.
_Avoid_: Machine Act, blanket stamp

**Rejected Plate**:
A plate marked `disposition='reject'` or `quality_tier='reject_bad'`, excluded from training, Anchor promotion, and `Chromatic_Nodes` `TaxonomyCatalog` results.
_Avoid_: Locked Plate, deleted file

**Archived Plate**:
A plate marked `disposition='archive'` or recorded in `archived_plates_log`, preserved on disk while hidden from active review queues and `Chromatic_Nodes` `TaxonomyCatalog`.
_Avoid_: Rejected Plate, trashed plate

**Depth Tag**:
A structured human annotation in `plate_depth_tags` recording anatomical site, insertion depth level (1–5), camera angle, fluid presence/volume, cast scale, quality tier, and review status.
_Avoid_: label, score, caption

**Act-Depth Review**:
The visual review workflow (`/act-depth` on `:8199`) for auditing a shoot's plates, sidecars, and depth tags before locking them into the Reference Library.
_Avoid_: gallery check, QA sheet

**Gated Hook Ladder**:
The 3-stage boundary discipline (`Prototype` → `Boundary Lock` → `Automated Gate`) that keeps experimentation hook-free while automatically enforcing sibling-repo, DB-safety, and contract invariants in `scripts/preflight.py`, `.githooks/`, and CI.
_Avoid_: gating throwaway prototypes, manual checklist drift
