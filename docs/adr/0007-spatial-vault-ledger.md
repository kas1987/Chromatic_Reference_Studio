# ADR-0007: 3D/4D Spatial Vault Ledger & Read-Only Contract

- **Status:** accepted
- **written_by:** antigravity-agent
- **source_evidence:** adhd-grilling#pass-1-spatial-vault
- **confidence_tier:** locked_human
- **supersedes_id:** null

## Context

The D:\ generation stack already has `SAM3DBody`, `4D-Humans` (`HMR 2.0`), parametric quadrant mannequins (`q1–q4.glb`), and the headless `moderngl` rig renderer (`render_3d_rig_passes.py`). Previously, `.glb` meshes and rendered depth/normal passes were scattered across `D:\.116_Ref_Media\assets\rigs\` and `D:\.116_Ref_Media\maps\` with no SQLite ledger, no automated clay-only gate, and ad-hoc legacy bucket names (`templates/surface`, `partner`).

## Decision

1. **Decoupled SQLite Ledger (`spatial_vault.db`):**
   - Create `D:\.116_Ref_Media\spatial_vault\spatial_vault.db` in `WAL` mode with `PRAGMA foreign_keys = ON`, isolated from `reference_library.db`.
   - Organize assets into three directory trees under `D:\.116_Ref_Media\spatial_vault\`:
     - `01_meshes_3d/{parametric_quadrants,single_subject,multi_subject}`
     - `02_sequences_4d/`
     - `maps/{depth,normal,pose,depth_tags}`
   - Store all file paths in SQLite as portable vault-relative POSIX strings (`*_rel_path`).

2. **Ownership & Read-Only Boundary:**
   - `D:\.115_Chromatic_Reference_Studio` (`src/reference_studio/spatial_vault/` and `scripts/init_spatial_vault.py`) is the sole R/W owner of `spatial_vault.db`.
   - Downstream consumers (`D:\.110_Chromatic_Nodes`, `D:\.125_RedNight_Studio`, `KREA_BUS`) open `spatial_vault.db` strictly read-only (`?mode=ro`).

3. **Canonical Acts Contract:**
   - `spatial_rig_3d.interaction_bucket` enforces the 7 single-sourced `CANONICAL_ACTS` from `canonical_acts.json` (`body_only`, `solo`, `oral`, `hands_and_feet`, `one_site_penetration`, `multi_insertion`, `fluid_result`).
   - Legacy `rig_presets.json` buckets map deterministically on import (`templates/surface` -> `body_only`, `partner` -> `one_site_penetration`).

4. **CPU Clay-Only Gate (`is_verified = 1`) & `dHash` Deduplication:**
   - Pure-Python glTF 2.0 binary validation (zero `trimesh` dependency in `.115`): requires `0.55m <= height_m <= 1.90m`, `|min_y| <= 0.05m`, zero embedded `images`/`textures`/`TEXCOORD_0`, and allows `COLOR_0` only when monochrome/uniform clay.
   - Store 64-bit `depth_dhash` on `rig_rendered_pass`. Exempt `parametric_quadrant` mannequins (`Q1–Q4`) from dedup; deduplicate extracted rigs within `(quadrant_fit, interaction_bucket, pose_tag, preset_id)` at Hamming distance `<= 4`.

5. **Non-Destructive Rollout:**
   - `init_spatial_vault.py` copies existing `assets/rigs/*.glb` and `maps/` passes into `spatial_vault/` without moving or deleting legacy files until downstream consumers cut over.

## Ingestion safeguards

Validate clip paths and selected keyframes before copying. Identical mesh bytes
share a rig. Conflicting files at an existing destination stop the import.
The sequence, rig and keyframe rows commit together. A filesystem failure can
leave new, unregistered copies. A retry reuses byte-identical files.

Mining reads the source ledger in read-only mode. The extractor receives a
temporary catalog restricted to selected candidates and a private staging directory.
Use the dry-run flag for a CPU-only preview. The separate extraction step still
requires an idle router and explicit authorization.
