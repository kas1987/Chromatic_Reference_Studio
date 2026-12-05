# Album-Scoped VLM Prefill and Suggestion Isolation

- **Status:** accepted
- **written_by:** cursor-agent
- **source_evidence:** grill-with-docs#album-vlm-prefill-2026-12-03
- **confidence_tier:** locked_human
- **supersedes_id:** null

## Context

`shoot_plates.act_group` carries ingest-level **Machine Act** stamps (for example, `album_614957` had 28 partnered penetration/oral plates stamped `solo`), while manual `:8199` tagging covers only 76 rows in `plate_depth_tags`. Live benchmarks across 5 local VLMs (`vlm-nsfw`, `vlm-instruct`, `vlm-caption`, `vlm-caption-v45`, `gemma4-12b`) plus CPU `NudeNet 640m.onnx` (`1.6–1.9 s/plate`) and `Chromatic_FluidDecomposer` showed that:

- Generic extract prompts and `dual_pass` hallucinate `Cum On Pussy` on dry oral/penetration plates, whereas falsifiable exclusion prompts plus `NudeNet`-guided face/oral crops eliminate false fluid alarms (`0/136` on `album_614957`).
- No local 8B or 12B VLM reliably separates `vaginal` from `anal` (`insertion_site`).
- Running `gemma4-12b` (`~19 s/plate` full-frame with thinking-token timeouts) on whole albums is ~10× slower and less accurate on 7-act classification (`43–50%`) than `NudeNet` + `vlm-caption-v45` (`56.7%` cold baseline on 30 plates, `1.5–1.6 s/plate` VLM), while both cannot share 12 GB VRAM concurrently.

## Decision

1. **Wedge & runtime boundary:** Target **7-act + `fluid_presence` prefill** first; act-depth (`depth_level`, `camera_angle`) and `Caption Export` remain human-triggered downstream. Keep v1 batch runners in Stage 1 prototype space (`D:\.116_Ref_Media\prototypes\vlm_runs\`) emitting `chromatic.album_vlm.v1` JSONL with `draft_llm` / `vlm_audited` provenance and zero auto-written Kohya `.txt` sidecars on pool plates.
2. **Two-stage bulk pipeline (`NudeNet` + `vlm-caption-v45`):** Run `NudeNet 640m.onnx` first (CPU or pre-VLM GPU, mapping boxes back to original plate coordinates) to supply anatomical counts and ephemeral in-RAM ROI crops, then load `qwen3-vl-8b-nsfw-caption-v4.5` (`vlm-caption-v45`) for full-frame 7-act + conditional `face_roi` / `pen_roi` passes with `NudeNet` consistency guards (such as downgrading false `multi_insertion` when `oral_contact=false` and `MALE_GENITALIA_EXPOSED <= 1`). Exclude `gemma4-12b` from bulk album prefill; reserve it strictly for optional post-lock fluid spot-checks or keeper captioning.
3. **Strict `insertion_site` abstention & orthogonality:** Always abstain `insertion_site` (`value: null`, `confidence: "abstained"`, `reliable: false`) in VLM output, keeping any raw VLM guess strictly as non-binding diagnostic metadata. Keep `act_group` and `fluid_presence` orthogonal (`oral`, `one_site_penetration`, and `multi_insertion` stay on their act when fluid is present; `fluid_result` requires `semen_visible=true` and is never emitted when `semen_visible=false`).
4. **Read-only Album Character Context:** Merge `CHARACTER_PROFILE.v2.json` and `CHARACTER_PROFILE.json` in memory (`v2` structured fields win over `v1` nulls; `v1` `identity_tags` supply fallback identity cues; `source_profiles` remain raw notes). Record only profile paths and a compact trait summary in JSONL without mutating Atlas files; omit context when `atlas_profile` is missing or mixed.
5. **SQLite isolation & precedence (`plate_vlm_suggestions`):** Import `draft_llm` / `vlm_audited` **Machine Suggestions** into a dedicated `plate_vlm_suggestions` table keyed by `plate_file`, never directly into `plate_depth_tags`. Promote into `plate_depth_tags` only when a human saves or locks a plate in `:8199`. Precedence in `:8199`: **`Training Act`** (`locked_human` / `locked`) > **`Machine Suggestion`** (prefill + disagreement badge against `shoot_plates.act_group`) > **`Machine Act`** (`shoot_plates.act_group`, preserved read-only as ingest evidence).
6. **Gold gate before `:8199` wiring:** Do not modify `:8199` `server.py` or UI until a **50-plate human-verified gold set** passes: `>= 98%` JSON validity, `>= 80%` 7-act accuracy, `< 10%` false-positive fluid rate, and `0%` un-abstained `insertion_site`.

## Considered Options

- **Running `gemma4-12b` across every plate in an album:** Rejected because 12 GB VRAM prevents co-residency with an 8B scanner, full-frame 12B latency is ~13× slower (`~19 s/plate` vs `~1.5 s/plate`), thinking-token exhaustion caused 30% parse failures on busy multi-person shots, and it still misclassified `anal` plates as `vaginal`.
- **Using `Chromatic_FluidDecomposer` CPU masks or `dual_pass` for act/fluid classification:** Rejected because LAB TopHat keys on bright pale-skin/window highlights (`060`, `140`) and `dual_pass` triggered false `Cum On Pussy` on dry oral/penetration plates.
- **Writing `draft_llm` rows directly into `plate_depth_tags` or overwriting `shoot_plates.act_group`:** Rejected to protect human-review tables and ingest provenance from unreviewed model output.

## Consequences

- Operators review unreviewed albums in `:8199` with pre-sorted acts and disagreement flags without polluting `Training Act` consumers (`Chromatic_Nodes`, `RedNight_Studio`).
- Bulk album processing fits cleanly inside the 12 GB RTX 4070 mutex (~4–9 min per ~136-plate album depending on CPU vs pre-VLM GPU NudeNet) with one VLM load.
