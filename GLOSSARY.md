# Chromatic_Reference_Studio

Standalone curation, depth-tagging, and review studio owning the studio's reference plate library and metadata ledger.

## Language

**Reference Library**:
The curated catalog of reference plates, masks, and metadata ledgers owned for writes by `Chromatic_Reference_Studio` and read-only by downstream consumers.
_Avoid_: ref bucket, image dump, taxonomy DB

**Plate**:
A single curated reference image tracked in the Reference Library with provenance, quality tier, and optional depth or act tags.
_Avoid_: asset, sample, frame

**Canonical Act**:
One of the seven studio-wide act categories (`body_only`, `solo`, `oral`, `hands_and_feet`, `one_site_penetration`, `multi_insertion`, `fluid_result`) used to classify plates across both curation and prompting.
_Avoid_: tag, career flag, loose bucket

**Depth Tag**:
A structured human annotation on a plate recording anatomical site, insertion depth level (1–5), camera angle, quality tier, and review status.
_Avoid_: label, score, caption

**Act-Depth Review**:
The visual review workflow for auditing a shoot's plates, sidecars, and depth tags before locking them into the Reference Library.
_Avoid_: gallery check, QA sheet
