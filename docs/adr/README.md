# Reference Studio architecture decisions

All eight decisions below are accepted. The [glossary](../../GLOSSARY.md) defines the review and training terms.

| Decision | Scope |
| --- | --- |
| [0001](0001-reference-studio-ownership-boundary.md) | Reference Studio owns library writes and curation. |
| [0002](0002-canonical-acts-shared-contract.md) | The seven Canonical Acts remain the shared compatibility contract. |
| [0003](0003-dedicated-ref-media-root.md) | Reference Library data lives outside the checkout. |
| [0004](0004-shared-catalog-and-external-album-context.md) | The catalog retains album evidence and requires human locks for training. |
| [0005](0005-album-vlm-prefill-and-suggestion-isolation.md) | Model suggestions stay separate from reviewed labels. |
| [0006](0006-pure-facet-plate-taxonomy.md) | Independent Plate Facets coexist with legacy acts during migration. |
| [0007](0007-spatial-vault-ledger.md) | Spatial Vault owns a separate WAL ledger and portable mesh, map and sequence paths. |
| [0008](0008-curated-face-lock-tier-weighting.md) | Curated face locks take priority within the reference sample budget. |
