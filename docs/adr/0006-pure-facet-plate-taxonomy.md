# ADR-0006: Pure-Facet Plate Taxonomy (Retiring Act Groups)

- **Status:** accepted
- **written_by:** antigravity-agent
- **source_evidence:** grill-with-docs#clean-slate-reset
- **confidence_tier:** locked_human
- **supersedes_id:** null

## Context

The legacy seven-item `CANONICAL_ACTS` contract (`ADR-0002`) forced every plate into a single mutually exclusive "Act Group" (`body_only`, `solo`, `oral`, `hands_and_feet`, `one_site_penetration`, `multi_insertion`, `fluid_result`). In practice, that hierarchy mixed participant count (`solo`), penetration count (`one_site_penetration`, `multi_insertion`), non-sexual framing (`body_only`), and aftermath (`fluid_result`), creating constant ambiguity and multi-act collisions (1,134 plates with secondary act signals).

## Decision

1. **Retire Forced Act Groups:** Replace single-bucket Act Groups with **Plate Facets** (`contracts/plate_facets.json`), authored in `Chromatic_Reference_Studio` and synced to `D:\.116_Ref_Media\plate_facets.json`.
2. **Core 5 Independent Facets:**
   - `cast` (`solo` | `partner` | `multi`, single-select; 1 person + off-camera POV = `partner`)
   - `actions` (multi-select plain-English tags: `masturbation`, `toy`, `handjob`, `footjob`, `blowjob`, `cunnilingus`, `rimming`, `vaginal`, `anal`, `fisting`, `dp`, `dap`, `dvp`, `tp`, `facial`, `creampie`, `swallow`, `squirt`; `[]` = pose / non-sexual)
   - `anatomy_fluid` (`insertion_site`, `depth_level`, `fluid_presence`, `fluid_sources`, `fluid_amount`)
   - `camera_pose` (`pose`, `framing`, `camera_angle`, `expression`, `pov` boolean)
   - `scene_style` (`setting`, `lighting`, `styling`, `stress`)
3. **5-Surface Crosswalk:** `contracts/plate_facets.json` serves as the single source of truth across `Ref Media`, `Reference Studio`, `Atlas` (explicit `performer_aliases`, `atlas_slug = null` allowed with `source_profile` preserved), `Krea-2 / LoRA Captions`, and `Chromatic_Nodes`.
4. **Non-Destructive Rollout:**
   - Preserve all 3,287 existing plate files, maps, and `plate_depth_tags` rows in `reference_library.db`.
   - Add `cast_tier TEXT`, `actions_json TEXT`, and `pov INTEGER` to `plate_depth_tags` without dropping legacy columns.
   - Leave `taxonomy_blueprint.json` and `canonical_acts.json` intact until `validator.py`, `coverage.py`, `organize.py`, and `D:\.110_Chromatic_Nodes` (`TaxonomyCatalog`) are migrated in follow-up slices.

## Compatibility

The Depth Tagger at / accepts cast, actions and POV independently. Save a draft
or queue the plate for review to store facets alone. Locking a Training Act still
requires a Human Act. A machine suggestion cannot supply that value. Legacy
review links redirect to the tagger and the Act-Depth JSON APIs remain available.
