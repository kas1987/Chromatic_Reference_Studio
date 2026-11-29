# Chromatic_Reference_Studio owns reference_library.db writes and curation UIs

- **Status:** accepted
- **written_by:** antigravity-agent
- **source_evidence:** grill-with-docs#round-1
- **confidence_tier:** locked_human
- **supersedes_id:** null

`D:\.115_Chromatic_Reference_Studio` is extracted from `D:\.110_Chromatic_Nodes` as the sole owner of `reference_library.db` (schema, migrations, and writes), the unified `:8199` web server (`/` Depth Tagger and `/act-depth` Act-Depth Review), and all reference plate triage, audit, coverage, and organization tooling. `D:\.110_Chromatic_Nodes` remains a Comfy Registry-clean V3 custom node pack reading `REFERENCE_LIBRARY_ROOT` (`index.json` and media) read-only without taking an editable pip dependency on this repo, while `CANONICAL_ACTS` stays synchronized across both repos via a shared contract validated by parity tests. Once the migrated suite and `:8199` server are verified green in `D:\.115_Chromatic_Reference_Studio`, the moved scripts, HTML UIs, and tests are deleted from `D:\.110_Chromatic_Nodes` with no shim wrappers left behind.
