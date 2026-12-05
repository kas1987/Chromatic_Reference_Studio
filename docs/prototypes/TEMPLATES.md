# Prototype Brief & Verdict Templates

Copy these templates into `D:\.116_Ref_Media\prototypes\<exp_id>\` (mirrors live at `D:\.116_Ref_Media\prototypes\_templates\`).

---

## `BRIEF.md` Template

```markdown
# Experiment Brief — <exp_id>

- **Date:** YYYY-MM-DD
- **Domain:** curation | vlm_tagger | fluid_mask | gen_control | 3d_pose | operational_one_off
- **Target consumer:** Chromatic_Reference_Studio (:8199) | Chromatic_Nodes | RedNight_Studio | ComfyUI workflow
- **Related ADR / Issue:** <ADR-xxxx / #issue / none>

## Question / Hypothesis

<One or two sentences: what exact unknown or design fork are we testing?>

## Evaluation Slice

- **Input set:** <e.g., 30-plate benchmark / 50-plate gold set / album_402502 tail 140-150>
- **Baseline:** <Current method or previous run ID>

## Pass / Refute Criteria

- **Promote if:** <e.g., >= 80% 7-act accuracy, < 10% FP fluid, <= 2 s/plate>
- **Refute / Stop if:** <e.g., unmasked_mae > 5 px or JSON parse failures > 5%>
```

---

## `VERDICT.md` Template

```markdown
# Experiment Verdict — <exp_id>

- **Status:** active | promoted | refuted | superseded | operational_one_off
- **Date closed:** YYYY-MM-DD
- **written_by:** <agent-or-human>
- **source_evidence:** <metrics.json / summary.md / review.html>
- **confidence_tier:** verified_cpu | vlm_audited | locked_human | draft_llm
- **Consolidated in:** `docs/prototypes/PROTOTYPE_LEDGER.md#<anchor>` (and ADR/Issue if promoted)

## Measured Results

| Variant / Method | Key Metric 1 | Key Metric 2 | Latency | Visual Check |
|---|---:|---:|---:|---|
| `<baseline>` | ... | ... | ... | ... |
| `<candidate>` | ... | ... | ... | ... |

## Decision & Takeaways

- <What passed or failed against BRIEF.md criteria?>
- <What boundary, constraint, or failure mode did we learn?>

## Next Action & Cleanup

- **Code / ADR / Issue action:** <None | Open issue #... | Draft ADR-000x | Gate passed>
- **Artifact retention:** <Keep contact sheet only | Safe to prune crops/PNGs once confirmed | Active baseline>
```
