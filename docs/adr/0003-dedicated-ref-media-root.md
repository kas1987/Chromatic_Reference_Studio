# Dedicated Reference Library media root at D:\.116_Ref_Media

- **Status:** accepted
- **written_by:** antigravity-agent
- **source_evidence:** grill-with-docs#ref-media-cutover
- **confidence_tier:** locked_human
- **supersedes_id:** null

## Context

Previously, `REFERENCE_LIBRARY_ROOT` defaulted to `D:\.000_AI_Studio_Lib\media\reference-library`, coupling curated Reference Library plates and `reference_library.db` to the `AI_Studio_Lib` directory tree alongside ComfyUI render outputs (`.01_StudioShoot`, `.02_Audio`) and Studio Review staging folders.

## Decision

`D:\.116_Ref_Media` is the dedicated, flat `REFERENCE_LIBRARY_ROOT` for the studio's Reference Library:

1. **Flat self-contained root:** `D:\.116_Ref_Media` directly holds `reference_library.db`, `index.json`, `taxonomy_blueprint.json`, `canonical_acts.json` (when present), and all reference plate/map directories — with no redundant `reference-library/` nesting.
2. **Reference Library only:** ComfyUI-Art render outputs (`.01_StudioShoot`, `.02_Audio`) and Studio Review staging folders remain outside `D:\.116_Ref_Media`.
3. **Code vs. data separation:** `D:\.115_Chromatic_Reference_Studio` remains pure Git-tracked code, contracts, ADRs, and `GLOSSARY.md` (zero live DB or raw media). `D:\.116_Ref_Media` is a plain non-Git data directory.
4. **Clean cutover (no junction):** All fallback defaults in `D:\.115_Chromatic_Reference_Studio` and `D:\.110_Chromatic_Nodes` point directly to `D:\.116_Ref_Media`, reinforced by the Windows User environment variable `REFERENCE_LIBRARY_ROOT=D:\.116_Ref_Media`. No NTFS junction is kept at `D:\.000_AI_Studio_Lib\media\reference-library` so legacy callers fail loudly instead of masking drift.

## Consequences

- `Chromatic_Reference_Studio` (read/write) and `Chromatic_Nodes` (strictly read-only `?mode=ro`) resolve the same standalone `D:\.116_Ref_Media` root without depending on `D:\.000_AI_Studio_Lib`.
- Any unmigrated tool still pointing at `D:\.000_AI_Studio_Lib\media\reference-library` surfaces immediately rather than writing or reading through a hidden symlink.

