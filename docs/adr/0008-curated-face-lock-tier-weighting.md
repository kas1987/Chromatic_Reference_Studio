# ADR-0008: Prioritize curated face locks within the sample budget

- **Status:** accepted
- **written_by:** antigravity-agent
- **source_evidence:** antigravity brain `handoff-2026-12-09-kira-face-lock-promotion.md`
- **confidence_tier:** verified_cpu
- **supersedes_id:** null

## Context

`identity_check.SOURCE_TIERS` has always declared a curated identity tier:

```python
("collections/char_lora/face_lock", "collection_face_lock"),
```

No profile ever populated it (0 of 2871), so it contributed nothing and the gap went
unnoticed. Populating it for `kira_queen` exposed a second defect one layer down.

`run_identity_check` built its reference sample with:

```python
sampled = stratified_sample([p for p, _ in items], sample)
```

This discards the `(path, tier)` labels and samples evenly across the concatenated
list. Stages are enumerated before `SOURCE_TIERS`, so a curated lock occupies the
*tail* of a large gallery. Over 736 discovered images with a 24-plate budget the
sample points fall at indices 0…705 while the lock sat at 725…735 — **the lock
contributed zero vectors to the anchor** while the census cheerfully reported 11.

A lock that is discoverable but unweighted does not lock. The census is not evidence
of influence.

## Decision

Split sampling into "protected" and "bulk":

1. **`LOCK_TIER = "collection_face_lock"`** names the one tier that is human-curated,
   small and deliberate.
2. **`priority_sample(items, limit)`** emits every lock plate first (truncated to
   `limit` if the lock alone exceeds the budget), then fills the remainder with
   `stratified_sample` over all other tiers.
3. `run_identity_check` uses `priority_sample` instead of `stratified_sample`.
4. **Tier enumeration order is unchanged.** `discover_reference_images` still returns
   stages before `SOURCE_TIERS`, because `tests/test_identity_check.py` pins that
   contract: `items[0][1] == "stage_dup_clean"`, *"best provenance tier must come
   first"*. Fixing ordering would have violated a documented invariant and would still
   not have solved dilution.

## Consequences

- Profiles with no curated lock reduce **exactly** to the previous behaviour
  (`rest = all items`), so the change is a no-op for every profile that has not opted
  into the tier. `test_priority_sample_matches_stratified_without_a_lock` guards this.
- `kira_queen`: lock plates in the 24-sample **0 → 11**; the verifier's own reference
  anchor moves from **0.9118 to 0.9666** cosine against the stored centroid.
- The lock now carries ~46% of the anchor weight, so **a duplicated plate inside the
  lock double-counts**. Curation must gate on distinctness (drop at cos > 0.95), not
  only on face quality. `kira_queen`'s promoted 11-plate lock is deduped on exactly
  that rule.
- A lock larger than the sample budget is truncated in enumeration order, which
  silently prioritises whichever files sort first. Keep locks small enough to fit the
  budget; this is a known limitation, not a solved case.
- A zero budget selects all images, matching the existing stratified sampler.
  A full lock consumes the entire positive budget. Regression tests cover
  equal and oversized locks, excluded folders and unusable vectors.
