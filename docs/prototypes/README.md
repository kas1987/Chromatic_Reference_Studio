# Prototype Insight & Consolidation Workflow

Prototypes live on the **data side** (`D:\.116_Ref_Media\prototypes\`), while durable engineering decisions live on the **Git-tracked code side** (`D:\.115_Chromatic_Reference_Studio\docs\`). This workflow prevents raw PNGs, JSONL dumps, and probe scripts from piling up without a recorded takeaway.

## Code vs. Data Boundary (`ADR-0003`)

| Layer | Location | Git-Tracked? | Holds |
|---|---|---|---|
| **Raw Experiment Data** | `D:\.116_Ref_Media\prototypes\<exp_id>\` | No | Scripts, `.json`/`.jsonl` outputs, ROI crops, overlays, contact sheets, `review.html`, local `BRIEF.md` & `VERDICT.md`, plus `D:\.116_Ref_Media\prototypes\INDEX.md` |
| **Distilled Knowledge** | `D:\.115_Chromatic_Reference_Studio\docs\prototypes\PROTOTYPE_LEDGER.md` | Yes | Consolidated findings, measured metrics, promotion/refutation verdicts, open gaps, and links to target repos/issues |
| **Boundary Decisions** | `D:\.115_Chromatic_Reference_Studio\docs\adr\` | Yes | Accepted architectural contracts when a finding locks schema, runtime, or cross-repo boundaries (e.g., `ADR-0005`) |

## The 4-Step Insight Loop

Keep **Stage 1 (`Prototype`)** gate-free in code (`AGENTS.md` Gated Hook Ladder), while enforcing lightweight insight hygiene at start and end:

### 1. Start with a `BRIEF.md` (Before Heavy Runs)

Copy `D:\.116_Ref_Media\prototypes\_templates\BRIEF.md` into `D:\.116_Ref_Media\prototypes\<exp_id>\BRIEF.md` (or `<parent>\<sub_exp>\BRIEF.md` inside large buckets). Define:

- **Question / hypothesis:** What single unknown are we resolving?
- **Fixed evaluation slice:** Exact plates, albums, or gold set (prefer frozen slice IDs over changing ad-hoc picks).
- **Pass / refute criteria:** Quantitative floor or falsification condition before the run starts.
- **Target consumer:** Which repo/surface (`Chromatic_Reference_Studio`, `Chromatic_Nodes`, `RedNight_Studio`, ComfyUI workflow) would change if this passes.

### 2. Run & Produce Inspectable Evidence

- Store raw artifacts in `D:\.116_Ref_Media\prototypes\<exp_id>\` using `D:\.116_Ref_Media\...` paths (never stale `D:\.000_AI_Studio_Lib` paths).
- Emit machine-readable outputs (`metrics.json`, `.jsonl`) with provenance (`written_by`, `source_evidence`, `confidence_tier`, `supersedes_id`) and, for visual tasks, a compact contact sheet or `review.html` so human visual inspection is fast.

### 3. Close the Run with a `VERDICT.md`

Before moving on, write `VERDICT.md` inside the experiment folder (see `TEMPLATES.md`):

- **Status:** `active` | `promoted` | `refuted` | `superseded` | `operational_one_off`
- **Measured result:** Summary numbers against the brief's pass/refute criteria (plus visual notes if applicable).
- **Decision / takeaway:** What we now know to be true or false.
- **Next action:** Exact gate, ADR, GitHub issue, or cleanup step.

### 4. Consolidate into Git & Retire Heavy Artifacts

1. Update `D:\.116_Ref_Media\prototypes\INDEX.md` with the experiment's status and local path.
2. Add or update the experiment's entry in [`PROTOTYPE_LEDGER.md`](PROTOTYPE_LEDGER.md) in this repo.
3. If the finding locks a cross-repo contract or DB table, capture it in `docs/adr/` (like `ADR-0005`) and track implementation in GitHub Issues (`docs/agents/issue-tracker.md`).
4. Once `promoted`, `refuted`, or `superseded` is recorded in `PROTOTYPE_LEDGER.md`, heavy intermediate PNGs/crops in `D:\.116_Ref_Media\prototypes\` can be quarantined or deleted after explicit user confirmation — the insight survives in Git.

## Waves

- **Wave 1 (2026-11-27 to 2026-12-04):** Consolidated in [`PROTOTYPE_LEDGER.md`](PROTOTYPE_LEDGER.md) and [`WAVE1_VLM_MATRIX_AND_WAVE2_HANDOFF.md`](WAVE1_VLM_MATRIX_AND_WAVE2_HANDOFF.md).
- **Wave 2+:** Start each new experiment with `_templates/BRIEF.md` and close with `_templates/VERDICT.md` before folding into the ledger.

## Workstream Buckets

Organize experiments by what decision they inform rather than dumping mixed topics into one folder:

- **Curation & Tagging (`curation/` or `vlm_runs/`):** 7-act/fluid classifiers, `:8199` paint/review ergonomics, DB integrity audits, roster coverage.
- **Masks & Decomposition (`fluid_decomposer/`):** Fluid mask extraction, DeepFashion2/SAM segmentation, LAB heuristics vs human masks.
- **Generation & Control (`gen_control/`):** ComfyUI LoRA sweeps, `SetLatentNoiseMask` / hint-opacity grids, DA3/3D hand/pose control.
- **Operational One-Offs:** Batch repairs or cleanups on live shoots (mark `operational_one_off` so they are never mistaken for open R&D benchmarks).
