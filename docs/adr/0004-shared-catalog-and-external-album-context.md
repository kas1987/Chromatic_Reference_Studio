# Shared Reference Catalog Ledger and External Album Context

- **Status:** accepted
- **written_by:** cursor-agent
- **source_evidence:** grill-with-docs#shared-catalog-2026-12-03
- **confidence_tier:** locked_human
- **supersedes_id:** null

## Context

Previously, `D:\.116_Ref_Media\reference_library.db` held 128 curated Anchor Plates (`plates`), 3,209 Pool Plates (`shoot_plates`), 158 shoots (`shoots`), and 78 human rows (`plate_depth_tags`), while `D:\.102_Chromatic_Tele\.80_DBs\pipeline\reference_shoots.db` held a duplicate pool copy (`nsfw_album`, `nsfw_plate`) read by `Chromatic_Nodes`. Meanwhile, `RedNight_Studio` read only `plates.act_group` (ignoring `shoot_plates` and `plate_depth_tags`), `plate_depth_tags.plate_id` matched only 18 of 78 rows against `shoot_plates.id`, and `scrape_pornpics_shoots.py` discarded PornPics categories, site tags, channels, and performer links—leaving external album context disconnected from `pornpics_tags.db`.

## Decision

1. **Single shared catalog ledger:** `D:\.116_Ref_Media\reference_library.db` is the sole authoritative read/write store (owned by `Chromatic_Reference_Studio`) for both Anchor Plates (`plates`) and Pool Plates (`shoot_plates`), read strictly `?mode=ro` by `Chromatic_Nodes` and `RedNight_Studio`. `reference_shoots.db` is retired as a separate copy once consumers cut over (Nodes reads `reference_library.db` first and falls back to `reference_shoots.db` only when `shoot_plates` is empty, preserving existing `ref_shoot:` / `ref_lib:` item keys).
2. **Canonical plate join key:** `plate_file` (library-relative POSIX path) is the canonical join key across `plates`, `shoot_plates`, `plate_depth_tags`, and `plate_metadata_audit`, with `sha256` used for content deduplication. `organize` backfills mismatched `plate_depth_tags.plate_id` values.
3. **Training Act lock gate:** A `plate_depth_tags.act_group` row overrides a plate's Machine Act as a `Training Act` only when `review_status = 'locked'` OR `confidence_tier = 'locked_human'` (blocking unreviewed `draft` and unverified queue rows, and enforcing the same gate on `reviewed_only=1`).
4. **RedNight non-fluid shared lookup:** `RedNight_Studio` queries both `plates` and `shoot_plates` (anchors sorted first, optional `tier=anchor|pool|all`), resolving act via `Training Act` when locked else `Machine Act`, and filtering out rejected, archived, and fluid-barred plates per-plate (keeping clean poses from mixed-act shoots while barring any `fluid_result`, cum, cumshot, semen, or non-`none` `fluid_presence` frame).
5. **External PornPics DB + shoot provenance:** `D:\.115_Chromatic_Reference_Studio\data\pornpics\pornpics_tags.db` remains the dedicated External PornPics Taxonomy & Album DB, adding `external_album`, `external_album_tag`, and `external_album_performer` (performers matched to `atlas_profile` by exact slug only). `shoots` in `reference_library.db` stores a lightweight provenance snapshot (`source`, `external_gallery_id`, `external_url`, `channel`, `external_tags_json`). Both `TaxonomyCatalog` and RedNight expose `external_title`, `channel`, and `external_tags` as read-only search/display context without ever overwriting a plate's resolved act.
6. **v1 backfill and boundaries:** Backfill the 131 existing `pornpics_*` Reference Library shoots first and capture full PornPics page metadata automatically on future scrapes (`models.db` galleries are enriched only when promoted). `Chromatic_Photo_Studio` remains intentionally off `reference_library.db`.

## Considered Options

- Keeping `reference_shoots.db` and `reference_library.db` as dual synced stores (rejected: causes persistent act and review drift between Nodes and RedNight).
- Folding all PornPics tag/album tables into `reference_library.db` (rejected: keeps web-scrape taxonomy separate from the runtime Comfy/RedNight catalog).
- Letting external PornPics album tags auto-stamp `act_group` on plates or banning entire mixed-act shoots from RedNight (rejected: reintroduces blanket album mislabeling).

## Consequences

- Nodes, CUI, and RedNight read one consistent act definition from one ledger with zero broken `ref_shoot:`/`ref_lib:` workflow keys.
- Operators can query both *what the shoot is externally* (PornPics tags, categories, channel, performers) and *what each frame depicts internally* (Machine Act / locked Training Act).
