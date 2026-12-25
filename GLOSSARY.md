# Chromatic_Reference_Studio

Standalone curation, depth-tagging, and review studio owning the studio's reference plate library and metadata ledger.

## Language

**Reference Library**:
The curated catalog of reference plates, masks, and metadata ledgers (`reference_library.db`, `index.json`) stored in the dedicated non-Git root `D:\.116_Ref_Media` (`REFERENCE_LIBRARY_ROOT`, `ADR-0003`), owned for writes exclusively by `Chromatic_Reference_Studio` and consumed strictly read-only (`?mode=ro`) by downstream consumers (`D:\.110_Chromatic_Nodes` `TaxonomyCatalog`).
_Avoid_: ref bucket, image dump, taxonomy DB, Studio Lib media

**Plate**:
A single curated reference image tracked in the **Reference Library** with provenance, quality tier, and optional depth or act tags.
_Avoid_: asset, sample, frame

**Anchor Plate**:
A hand-curated example **Plate** filed on the canonical act shelf and prioritized first in reference selection.
_Avoid_: schema plate, pool plate

**Pool Plate**:
A shoot-sourced **Plate** registered in the shared **Reference Library** with pose, depth, and outline maps alongside its **Machine Act** and optional **Human Act**.
_Avoid_: raw scrape, unindexed still

**External Album Context**:
Source-site metadata for an ingested shoot (external URL, title, categories, site tags, channel, and named performers) stored to explain what the shoot is externally without overwriting any **Plate** act.
_Avoid_: Training Act, blanket shoot act

**Plate Facets**:
The five independent, orthogonal dimensions (`cast`, `actions`, `anatomy_fluid`, `camera_pose`, `scene_style`) defined in `contracts/plate_facets.json` (`ADR-0006`) that replace forced single-bucket Act Groups.
_Avoid_: act_group, single bucket, flat taxonomy

**Cast Tier**:
The frame-level participant count (`solo`, `partner`, `multi`), where `partner` includes two-person scenes with an off-camera POV limb or penis (`pov` tracked separately under `camera_pose`).
_Avoid_: cast_scale, legacy solo act

**Action Tag**:
A plain-English multi-select tag in `actions` (`masturbation`, `toy`, `handjob`, `footjob`, `blowjob`, `cunnilingus`, `rimming`, `vaginal`, `anal`, `fisting`, `dp`, `dap`, `dvp`, `tp`, `facial`, `creampie`, `swallow`, `squirt`). An empty list (`[]`) means pose / non-sexual framing.
_Avoid_: academic slug, forced single act_group

**Canonical Act** *(Legacy / Migrating)*:
One of the seven legacy studio-wide act categories (`body_only`, `solo`, `oral`, `hands_and_feet`, `one_site_penetration`, `multi_insertion`, `fluid_result`) retained temporarily in `canonical_acts.json` (`ADR-0002`) only until `Chromatic_Nodes` migrates to **Plate Facets** (`ADR-0006`).
_Avoid_: tag, career flag, loose bucket

**Machine Act**:
The act group ingest wrote on a plate (including album-level blanket stamps), retained as evidence after human review and never promoted to a Training Act.
_Avoid_: Training Act, ground-truth act

**Fine Act**:
The crosswalk id on a plate record (`oral_penetration_penis`, `hand_stimulation`), stored as `fine_act` for machine reads. It is not a caption and it is not an SDXL tag. `act_group` is the Canonical Act derived from it.
_Avoid_: sdxl_tag, visual_act, micro tag, Krea sentence

**Krea Sentence**:
One photographic sentence stored as `krea_sentence` on the same plate record, for a person to read and for the Krea 2 action slot. An empty string means no sentence yet.
_Avoid_: comma-tag line, 1girl prompt, Fine Act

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
The visual review workflow (Depth Tagger on `:8199` and `/api/act-depth/*`) for auditing a shoot's plates, sidecars, and depth tags before locking them into the Reference Library.
_Avoid_: gallery check, QA sheet

**Gated Hook Ladder**:
The 3-stage boundary discipline (`Prototype` → `Boundary Lock` → `Automated Gate`) that keeps experimentation hook-free while automatically enforcing sibling-repo, DB-safety, and contract invariants in `scripts/preflight.py`, `.githooks/`, and CI.
_Avoid_: gating throwaway prototypes, manual checklist drift

**Machine Suggestion**:
Structured output from a vision or language model about a **Plate** or album, stored with `draft_llm` or `vlm_audited` provenance; never a **Training Act** or **Caption Export** until a human lock.
_Avoid_: auto-tag, AI label, ground truth

**Caption Export**:
Human-locked natural-language text approved for LoRA or trainer manifests (`prompt_fragment`, **Krea Sentence**, or Kohya-style sidecar `.txt`), emitted only after review — not written directly from a VLM pass on pool **Plate** paths.
_Avoid_: machine caption, scrape line, comma-tag dump

**Album Character Context**:
The resolved Atlas performer bundle (identity, physical measurements, taxonomy assignments) attached to a shoot whose **Pool Plate** rows share one `atlas_profile`; used as read-only prompt context for album-scoped VLM batches, without mutating `CHARACTER_PROFILE` files.
_Avoid_: Training Act, blanket album act
