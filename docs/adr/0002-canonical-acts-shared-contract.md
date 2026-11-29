# Share CANONICAL_ACTS via a data-root JSON contract with dual-repo parity tests

- **Status:** accepted
- **written_by:** antigravity-agent
- **source_evidence:** grill-with-docs#round-2
- **confidence_tier:** locked_human
- **supersedes_id:** null

Both `Chromatic_Reference_Studio` and `D:\.110_Chromatic_Nodes` classify plates and prompts using the seven-item `CANONICAL_ACTS` vocabulary, yet `Chromatic_Nodes` must stay Comfy Registry-portable without taking a package dependency on `Chromatic_Reference_Studio`. We store the authoritative contract at `D:\.000_AI_Studio_Lib\media\reference-library\canonical_acts.json` alongside `reference_library.db`, retain identical inline fallback tuples in both repos for offline or portable execution, and enforce zero drift with a parity test in each repo.

## Addendum (2026-11-29): versioned copies

The contract is now also tracked as `contracts/canonical_acts.json` in BOTH repos (byte-identical). The parity tests always check the in-repo copy (never skipped), so CI enforces it; the live shelf file and the sibling repo's copy are compared when present. Change the acts in both repos together.

