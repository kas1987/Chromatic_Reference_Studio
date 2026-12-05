# Prototype Knowledge Ledger — Wave 1 Consolidation

- **written_by:** antigravity-agent
- **source_evidence:** D:\.116_Ref_Media\prototypes\wave1 (Wave 1: 2026-11-27 to 2026-12-04) + live runtime dirs at D:\.116_Ref_Media\prototypes\{act_depth_review,profile_coverage}
- **confidence_tier:** verified_cpu
- **supersedes_id:** null

Central Git-tracked consolidation of **Wave 1** experiments in `D:\.116_Ref_Media\prototypes\wave1\`. See [`README.md`](README.md) for the `BRIEF` -> `VERDICT` -> `PROTOTYPE_LEDGER` workflow and [`WAVE1_VLM_MATRIX_AND_WAVE2_HANDOFF.md`](WAVE1_VLM_MATRIX_AND_WAVE2_HANDOFF.md) for the complete Wave 1 VLM benchmark matrix and Wave 2 pick-up checklist.

---

## Summary Status Matrix

| Experiment / Track | Domain | Status | Primary Evidence | Target Consumer |
|---|---|---|---|---|
| `wave1/vlm_runs/` — Album VLM Prefill | `vlm_tagger` | **Promoted (`ADR-0005`, gold-gated)** | `reflib_batch_v2_20261204T025019Z.md`, `album_614957_vlm_summary_*.md`, `album_402502_vlm_summary_*.md` | `Chromatic_Reference_Studio` (`:8199`) |
| `wave1/vlm_runs/paint_demos/` | `curation` | **Active (needs spec/issue)** | `paint_demos/review.html`, `paint_demo_402502.py` | `Chromatic_Reference_Studio` (`:8199`) |
| `wave1/vlm_runs/act_control_probe/` | `gen_control` | **Evaluated (2026-12-04 `VERDICT.md`)** | `VERDICT.md`, `results.json`, `anal_bust_results.json`, `review.html` | ComfyUI workflow / `Chromatic_Nodes` |
| `wave1/track1_fluid_edit/` | `fluid_mask` / `gen_control` | **Refuted (closed 2026-12-04)** | `VERDICT.md`, `results.json`, `lora_matrix/results.json`, `decomposer_10_sweep/sweep_10_results.json` | None (negative lessons retained) |
| `wave1/album_402502_human_fluid_pilot/` | `fluid_mask` / `gen_control` | **Uncertain (mask result in `ADR-0005`; XY undecided)** | `pilot_results.json`, `145_xy_aspen_1024/xy_results.json`, `aspen_fresh_then_fluid/xy_results.json` | `Chromatic_Reference_Studio`, ComfyUI |
| `act_depth_review/` (kept at root) | `runtime_store` | **Live `:8199` runtime (`2,712` depth repairs logged)** | `depth_fill_report.json`, `depth_integrity_audit.json`, `depth_repair_log.jsonl`, `act_depth_corrections.jsonl` | `Chromatic_Reference_Studio` (`ReferenceLibrary.review_dir`) |
| `wave1/track2_3d_hands/` | `3d_pose` | **Refuted (closed 2026-12-04)** | `VERDICT.md`, `results.json` (Ticket `#50`, `wayfinder_map: 44`) | None (closed) |
| `wave1/album_402502_cumplate_tail/` + `wave1/` scripts + `wave1/watermark_test/` | `operational_one_off` | **Operational one-off** | `manifest.json`, `coverage_sens_062.json`, `batch_clean_album_402502.py`, `rebuild_cumplate_tail_402502.py` | `D:\.116_Ref_Media\shoots\album_402502\` |
| `profile_coverage/` (kept at root) | `runtime_store` | **Live `:8199` runtime cache** | `profile_coverage.jsonl` (2,874 rows) | `Chromatic_Reference_Studio` (`ReferenceLibrary.coverage_jsonl_path`) |

---

## Consolidated Findings by Track

### 1. Album VLM Prefill & 7-Act + Fluid Scanner (`wave1/vlm_runs/`) — Wave 1 Frontier

- **Status:** `promoted` to [`ADR-0005`](../adr/0005-album-vlm-prefill-and-suggestion-isolation.md) (pending 50-plate human gold gate before `:8199` wiring). Full model-by-model Wave 1 comparison matrix and Wave 2 pick-up checklist live in [`WAVE1_VLM_MATRIX_AND_WAVE2_HANDOFF.md`](WAVE1_VLM_MATRIX_AND_WAVE2_HANDOFF.md).
- **Verified findings:**
  - **2-stage `NudeNet 640m.onnx` + `vlm-caption-v45` beats `gemma4-12b`:** On 30 plates (`reflib_batch_v2_20261204T025019Z.md`), `vlm-caption-v45` + face ROI scored `17/30` (`56.7%`) exact 7-act in `55.62 s` (plus `54.19 s` NudeNet CPU = `1.81 s/plate`), vs `gemma4-12b` full-frame `13/30` (`43.3%`) in `576.01 s` (`19.2 s/plate`) with parse failures on multi-person frames.
  - **Strict `insertion_site` abstention required:** On `album_614957` (`136` plates, `562.46 s` total, `177/177` JSON parse OK), `v45` raw hints guessed `vaginal` on `28/32` `anal_penetration` plates and `anal` on only `2/32`.
  - **CPU LAB TopHat fluid masks rejected for bulk tagging:** `reflib_fluid_decomposer_20261204T022428Z.md` (`use_sam=False`) took `12.5–48.6 s/plate` and flagged `3.87%` L1 fluid on dry `060` (`9.65%` inside face mask) and `0.17%` on `001`. Falsifiable `v45` + face ROI yielded `0/136` false fluid alarms on `album_614957`.
  - **Blanket DB `solo` stamps exposed:** On `album_614957`, `28/34` `db=solo` rows shifted to partner acts (confirmed by NudeNet `MALE_GENITALIA_EXPOSED >= 1` on `27/28`).
- **Open gaps:**
  - `v45` over-predicted `multi_insertion` (`21` vs `2` DB on `album_614957`) and missed `6` `body_only` plates where NudeNet saw `MALE_GENITALIA_EXPOSED` / `ANUS_EXPOSED`. Conditional `pen_roi` + `multi_insertion` guards (`multi_insertion_to_one_site`, `no_semen_demote_fluid_result`) need validation against the **50-plate human gold gate** (`>= 98%` JSON valid, `>= 80%` 7-act, `< 10%` FP fluid, `0%` un-abstained `insertion_site`).

### 2. Paint Brush-Mask Taxonomy (`wave1/vlm_runs/paint_demos/`)

- **Status:** `active` (interactive `review.html` exists; needs promotion into `:8199` paint/mask spec or issue).
- **Verified findings (`review.html`):**
  - Defines 4 orthogonal brush channels on `album_402502` (`141`, `146`, `143`, `069`, `097`): `W` (fluid), `S` (shaft), `Q` (insertion), `T` (avoid, e.g., eyes).
  - Notes key UX/modeling lessons: `site=anal` is a discrete click/tag rather than a painted mask; heuristic `Q` blobs misfired on `069` and `097`; `T` avoid masks protect eyes during fluid edits.

### 3. Act-Control Comfy Probes (`wave1/vlm_runs/act_control_probe/`)

- **Status:** `evaluated` (`VERDICT.md` written 2026-12-04).
- **Recorded runs:** `results.json` (`112_anal_depth` vs `112_anal_off`, `028_oral`, `069_hands`, `058_couple`, `141_fluid`, `19.1–38.1 s`) and `anal_bust_results.json` (`125_bust`, `112_side`, `085_side`, `130_legs`, `107_overhead`, `15.1–18.1 s`).
- **Visual verdict:**
  - **Depth Control (`0.45`) wins on medium/wide poses:** `112_anal_depth` (`31.3 s`) preserved the prone doggy/anal angle and stripped Character B's back tattoo, whereas `112_anal_off` (`38.1 s`) flipped to supine missionary. `058_couple`, `028_oral`, and `141_fluid` (`19.1 s`) also held layout cleanly.
  - **Depth Control fails on tight macro crops:** `069_hands` (`21.1 s`) turned a tight two-finger macro depth map into a hallucinated full frontal spread-leg shot because close-up depth blobs lack semantic context.
  - **`RefEdit Mode A` (`denoise 0.82` + matching act LoRA/prompt) beats Depth Control on tight contact (`112_side`, `125_modeA`, `107_overhead`, `15.1–18.1 s`)**, provided act LoRA/prompt is included (`141_aspen` without act LoRA drifted to two clones on a beach). `Z3`-only `img2img` (`0.42`) left heavy Character B identity/tattoo/watermark bleed.

### 4. Fluid Edit, LoRA Matrix & Decomposer Sweep (`wave1/track1_fluid_edit/`)

- **Status:** `refuted` (closed 2026-12-04 — concluded this fluid-edit track was not helpful enough to pursue; `VERDICT.md` written).
- **Retained negative lessons (from `results.json`, `lora_matrix`, `decomposer_10_sweep`):**
  - `krea2_identity_edit_v1_2` + `Krea2EditModelPatch(ref_boost=2.0)` (`varE`) caused severe unmasked drift (`unmasked_mae_px = 69.591`, `face_cosine = 0.4442`, `73.65 s`) vs `SetLatentNoiseMask` (`unmasked_mae_px = 1.16`).
  - Even with `SetLatentNoiseMask`, fluid LoRAs in `lora_matrix` shifted eye pixels (`eye_max_delta_px = 93–98 px`), reinforcing why `paint_demos` introduced a `T avoid` eye channel.
  - Unfiltered CPU LAB TopHat leaked `75.07–78.44%` onto clothing (`DeepFashion2` cut leak to `0.47–0.58%`; `SAM ViT-L` reached `F1 = 0.2435`).
- **Cleanup:** Safe to prune or archive `D:\.116_Ref_Media\prototypes\wave1\track1_fluid_edit\` once confirmed.

### 5. Human vs. Auto Fluid Mask Pilot (`wave1/album_402502_human_fluid_pilot/`)

- **Status:** `uncertain` (mask comparison reinforces `ADR-0005` rejection of CPU LAB TopHat; unclear whether the Aspen XY fluid-edit grids have any remaining value given `track1_fluid_edit` was refuted).
- **Verified metrics (`pilot_results.json`):** On `album_402502` tail plates (`140–150`), `auto` (`cpu_lab_tophat_person_*`, `6.5–13.2 s`) consistently over-predicted coverage vs `human` (`upstream_mask`, `5.0–5.6 s`) — e.g. `149`: `17.75%` vs `1.87%`; `140`: `8.11%` vs `0.45%`; `145`: `7.18%` vs `2.97%`.
- **Open decision:** Decide whether to keep `pilot_results.json` findings only and close/archive the Aspen XY sub-runs (`145_xy_aspen_1024`, `aspen_fresh_then_fluid`, `composite_qa_plate_145`, `fluid_only_plate_145`).

### 6. Live `:8199` Runtime Stores Kept at `prototypes\` Root (`act_depth_review/`, `profile_coverage/`)

- **Status:** `live_runtime` — intentionally **not moved into `wave1\`** because `src/reference_studio/library.py` (`ReferenceLibrary.review_dir` and `ReferenceLibrary.coverage_jsonl_path`), `act_depth.py`, `coverage.py`, and the pytest suite read/write them at `D:\.116_Ref_Media\prototypes\{act_depth_review,profile_coverage}`.
- **Verified metrics (`act_depth_review/`):**
  - `depth_fill_report.json`: Generated `130` pose+depth pairs (`skipped: 756`, `failed: 43`, matching the 43 `< 512 px` thumbnail plates).
  - `depth_integrity_audit.json`: Flagged `plates_bad: 8` (`120` good) and `shoot_plates_bad: 2688` (`521` good) with `reason: "grayscale_copy"` (`corr ~0.868–0.999`).
  - `depth_repair_log.jsonl` (`2,712` rows by `repair_fake_depth_maps.py`): Already ran afterward (`2,695` `shoot_plates` + `17` `plates`), and spot-checking current depth PNGs on disk (`2026-12-04`) confirms `corr` dropped from `~0.998` to real depth values (`-0.53` to `0.52`).
- **`profile_coverage/profile_coverage.jsonl`:** `2,874`-row `chromatic.profile_coverage.v1` JSONL read/written by `ReferenceLibrary.coverage_jsonl_path`.

### 7. 3D Hand / Mesh Projection (`wave1/track2_3d_hands/`)

- **Status:** `refuted` (closed 2026-12-04 — concluded not helpful enough to pursue; `VERDICT.md` written).
- **Recorded run (`results.json`, Ticket `#50` / `wayfinder_map: 44`, `10.25 s`):** `01_da3_baseline.png` (`98.27%` nonzero) vs `02_mesh_y0`..`04_mesh_y_minus10` (`4.19–4.26%` nonzero).
- **Cleanup:** Safe to prune or archive `D:\.116_Ref_Media\prototypes\wave1\track2_3d_hands\` once confirmed.

### 8. Operational One-Offs (`wave1/album_402502_cumplate_tail/`, `wave1/watermark_test/`, scripts)

- **`wave1/album_402502_cumplate_tail/`, `wave1/batch_clean_album_402502.py`, `wave1/rebuild_cumplate_tail_402502.py`, `wave1/album_402502_tag_status.json`, `wave1/watermark_test/`:** `operational_one_off` cleanup/rebuild on `album_402502` tail (`140–150`). Safe to archive once confirmed no longer referenced.
