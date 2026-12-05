# Wave 1 VLM Matrix & Wave 2 Pick-Up Guide

- **written_by:** antigravity-agent
- **source_evidence:** D:\.116_Ref_Media\prototypes\wave1\vlm_runs (2026-12-03T20:38 to 2026-12-04T00:44 local)
- **confidence_tier:** verified_cpu
- **supersedes_id:** null

Complete inventory of **Wave 1** VLM models, prompt modes, hybrid pipelines, and Comfy act-control probes tested in `D:\.116_Ref_Media\prototypes\wave1\vlm_runs\`, so **Wave 2** can resume without re-running answered comparisons.

---

## 1. VLM Models & Prompt Strategies Tested in Wave 1

### A. Initial 5-Plate Diagnostic Probes (`001`, `087`, `028`, `060`, `140`)

| Run / File | Model(s) | Prompt / Strategy | Outcome & Key Finding |
|---|---|---|---|
| `reflib_sampler_20261204T013842Z.md` | `vlm-nsfw`, `vlm-instruct`, `vlm-caption`, `vlm-caption-v45`, `vlm-huihui-9b` | `vision_extract` (`EXTRACT_PROMPT`) | **Failed for act & fluid:** All 4 working models returned `canonical_guess=None` and hallucinated `Cum On Pussy` on dry `028` (`oral`) and `060` (`one_site_penetration`); `vlm-caption` & `vlm-caption-v45` missed `140` (`Cum On Face`) or emitted false genital fluid on `028`/`060`. `vlm-huihui-9b` failed JSON parsing (`5/5` errors). Latency `2.2–5.0 s/plate`. |
| `reflib_rerun_act_20261204T014935Z.md` | `vlm-nsfw`, `vlm-instruct`, `vlm-caption-v45` | `vision_extract + dual_pass` | **False alarms worsened:** `dual_pass=True` marked `fluid=True, confirmed=True` (`Cum On Pussy`) on dry `028` and `060` across all 3 models, and `vlm-nsfw`/`vlm-caption-v45` mis-labeled `140` (`Cum On Face`) as `Cum On Pussy`. |
| `reflib_rerun_act_20261204T014935Z.md` + `reflib_060_gated_20261204T015416Z.md` | `vlm-nsfw` | `gallery waves` (`W4` + `W5`) | **Unreliable on act/fluid/site:** On `028` (`oral`) emitted `facial` + `fluid_cue=True`; on `140` (`fluid_result`) emitted `blowjob_only` (`oral`) + `fluid_cue=True`; on `060` (human-verified `vaginal`) guessed `anal` (`apply_w4_gates` did not catch it). |
| `reflib_nudenet_sam_20261204T021906Z.md` | `NudeNet 640m.onnx` + `SAM ViT-B` (CPU) | Geometry-only pre-pass | **NudeNet fast & useful; SAM CPU too slow:** NudeNet CPU `1.63 s/plate` (`986 ms` load) gave reliable anatomy boxes + `penis-face` / `vulva-anus` distances. `SAM ViT-B` on CPU took `13.14 s/plate` (too slow for bulk). |
| `reflib_fluid_decomposer_20261204T022428Z.md` | `Chromatic_FluidDecomposer` (`use_sam=False`) | CPU LAB TopHat | **Rejected for bulk (`ADR-0005`):** `12.5–48.6 s/plate` CPU; triggered `3.87%` L1 coverage (`9.65%` in face mask) on dry `060` and `0.17%` (`2.7%` in NudeNet face box) on `001`. |
| `reflib_vlm_falsifiable_20261204T022734Z.md` | `vlm-caption-v45`, `vlm-instruct`, `vlm-nsfw` | Falsifiable exclusion prompt + NudeNet ROI crop | **Breakthrough on fluid:** Zero false `semen_visible=True` on `001`, `087`, `028`, `060` across all 3 models (`1.47–2.16 s/plate` full, `0.70–1.87 s` ROI). On `140`, ROI crop recovered `canonical_act=fluid_result, semen_visible=True` across all 3 (`v45` caught `semen_visible=True` on full frame too). |
| `reflib_vlm_falsifiable_extra_20261204T023226Z.md` | `vlm-caption`, `vlm-gemma4-12b` | Falsifiable prompt + ROI (`default tokens`) | `vlm-caption` matched `001`, `028`, `140` (with ROI) in `1.57–2.16 s`. `vlm-gemma4-12b` returned `None` on all 5 plates (`6.7–7.3 s`) due to thinking-token truncation. |
| `reflib_gemma4_probe_20261204T023457Z.md` | `gemma4-12b` QAT uncensored (`max_tokens=1400`) | Falsifiable prompt + ROI | Raising `max_tokens=1400` fixed parse on 5 plates (`10.3–22.7 s` full, `5.3–11.5 s` ROI), catching `060=vaginal` and `140` ROI=`fluid_result`, but ~10× slower than 8B. |

---

### B. 30-Plate Multi-Act Benchmarks (Locked Truth Slice Across All 7 Acts)

| Run / File | Pipeline Combination | Total Time | 7-Act Exact | `insertion_site` (`vaginal`/`anal`) | `fluid_visible` | Notes / Why Won or Lost |
|---|---|---:|---:|---:|---:|---|
| `reflib_batch_pipeline_20261204T023842Z.md` | `NudeNet CPU` (`1.91 s/pl`) -> `vlm-caption-v45` full + face ROI (`1.48 s/pl`) | — | `13/30` (`43.3%`) | `3/6` | — | Early pipeline v1 (`0` abstentions on site). |
| `reflib_batch_pipeline_20261204T023842Z.md` | Hybrid (`NudeNet` -> `v45` -> `gemma4-12b` ROI) | — | `13/30` (`43.3%`, `15/30` allowing `oral+fluid`) | `3/6` | — | Did not beat `v45` on 7-act accuracy. |
| **`reflib_batch_v2_20261204T025019Z.md`** | **`vlm-caption-v45` + face ROI** (with `NudeNet CPU` `54.19 s` = `1.81 s/pl`) | **`55.62 s` VLM** (`109.8 s` w/ NN) | **`17/30` (`56.7%`)** | **`5/7`** | `20/24` (`83.3%`) | **Best speed + 7-act accuracy winner of Wave 1 (`ADR-0005`).** |
| `reflib_batch_v2_20261204T025019Z.md` | Layered (`NudeNet` -> `v45` -> `gemma4-12b` 25 ROI calls = `224.13 s`) | `333.9 s` | `16/30` (`53.3%`) | `2/7` | `22/24` (`91.7%`) | Gemma ROI helped fluid recall slightly, hurt 7-act & site, +4× slower. |
| `reflib_batch_v2_20261204T025019Z.md` | `gemma4-12b` full-frame only | `576.01 s` (`19.2 s/pl`) | `13/30` (`43.3%`) | `1/7` | `22/24` (`91.7%`) | `ERR` (token exhaustion/parse fail) on `9/30` multi-person/busy plates. |
| `reflib_batch_v2_20261204T025019Z.md` | `NudeNet` + `gemma4-12b` full + ROI | `854.3 s` | `15/30` (`50.0%`) | `0/7` | `23/24` (`95.8%`) | Slowest, worst site accuracy (`0/7`), best raw fluid recall (`95.8%`). |

---

### C. Full-Album Stress Runs (`NudeNet CPU` + `vlm-caption-v45` + Album Character Context)

| Album / File | Plates | Wall Clock | JSON Parse | Key Metrics & Guard Findings |
|---|---:|---:|---:|---|
| `album_614957_vlm_summary_20261204T032348Z.md` (`clara_g`) | 136 | `562.46 s` (`9m 22s`: NN `269.55 s` + v45 `274.61 s` w/ `41` ROIs) | `177/177` (`100%`) | `0/136` false fluid hits; `136/136` `insertion_site` abstained (`v45` raw guessed `vaginal` on `28/32` anal plates). Exposed `28/34` `db=solo` stamps as partner acts. Over-predicted `multi_insertion` (`21` vs `2` DB) and false-negatived `6` `body_only` plates where NudeNet saw genitalia/anus. |
| `album_402502_vlm_summary_20261204T033741Z.md` (`aidra_fox`) | 138 | `594.02 s` (`9m 54s`: NN `299.93 s` + v45 `275.04 s` w/ `34` face + `2` pen ROIs) | — | Guards triggered: `multi_insertion_to_one_site: 3`, `no_semen_demote_fluid_result: 2`. Found `3` `semen_visible=True` hits (`141` -> `oral`, `146`/`149` -> `fluid_result`). Reclassified `23/26` `db=solo` stamps. |

---

## 2. Comfy Act-Control & Paint-Mask Probes in Wave 1 (`vlm_runs/`)

- **Paint Brush-Mask Taxonomy (`paint_demos/review.html`, `paint_demo_402502.py`):**
  - 4 mask classes (`W` fluid, `S` shaft, `Q` insertion, `T` avoid) tested on 5 `album_402502` plates (`141`, `146`, `143`, `069`, `097`). Notes heuristic blob placement errors (`069`, `097`), eye protection (`T`), and that `site=anal` is a discrete click rather than a painted mask.
- **Comfy Act-Control Probes (`act_control_probe/`, 11 scripts):**
  - Base stack: `GonzalesKrea_V1w4a8-int8_v0001.safetensors` + `qwen3vl_4b_fp8_scaled.safetensors` + `qwen_image_vae.safetensors`.
  - Variants probed:
    - Depth on vs. off (`act_control_probe.py`: `112_anal_depth` `31.3 s` vs `112_anal_off` `38.1 s`, `028_oral`, `069_hands`, `058_couple`, `141_fluid`)
    - Depth `0.6` + chest-line off + `ultra_real Z5 @ 0.3` (`act_control_112_d06.py`)
    - `Z3` identity-block-only img2img (`act_control_112_z3.py`, `act_control_aidra_z3.py`)
    - `StudioShoot_Krea2_RefEdit_Gonzales` Mode A vs Mode B (`act_control_125_refedit.py`)
    - Mode A pose-lock Aspen on `140–150` without cum LoRA (`act_control_140_aspen.py`), anal-angle + bust sentence (`act_control_anal_bust.py`), and Mode A tattoo-preserve + 2nd-partner facial (`act_control_anal_tatcum.py`).

---

## 3. Wave 2 Pick-Up Checklist (Where to Resume)

When starting **Wave 2** (under a `wave2/` bucket or new `BRIEF.md` folders):

1. **VLM Gold Gate & Guard Tuning (`ADR-0005`):**
   - Assemble the **50-plate human-verified gold set** (`>= 98%` JSON valid, `>= 80%` 7-act, `< 10%` FP fluid, `0%` un-abstained `insertion_site`).
   - Test targeted fixes surfaced in Wave 1:
     - Trigger conditional `pen_roi` when `canonical_act == "body_only"` and NudeNet detects `MALE_GENITALIA_EXPOSED > 0` or `ANUS_EXPOSED > 0` (targeting the 6 `body_only` misses on `album_614957`).
     - Tighten `multi_insertion` guard when `partner_count_visible == 1` and `oral_contact == False` and `MALE_GENITALIA_EXPOSED <= 1`.
     - Benchmark **GPU pre-VLM NudeNet** (`< 0.3 s/plate` vs `1.8 s/plate` CPU) inside the `Chromatic_Router` mutex before loading `vlm-caption-v45`.
     - Keep `gemma4-12b` strictly off bulk 7-act scans (only test as optional post-lock fluid spot-checker if needed).
2. **Comfy Act-Control & Depth Scorecard:**
   - Visually score the paired renders already generated in `wave1/vlm_runs/act_control_probe/` (`depth on` vs `off`, `Z3` img2img, `RefEdit Mode A` vs `B`) and write one concise Wave 2 baseline brief before running new Comfy grids.
3. **`:8199` Paint-Mask UX Spec:**
   - Translate `wave1/vlm_runs/paint_demos/review.html` (`W`/`S`/`Q`/`T` + discrete `site` click) into a small `:8199` UI design ticket once the `ADR-0005` gold gate clears.
