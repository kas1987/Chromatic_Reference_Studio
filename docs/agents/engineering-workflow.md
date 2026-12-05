# Engineering Workflow

Use this sequence for product and engineering work in this repository. `ask-matt` is the router; the skills below are available from the shared skills installation. Follow the project boundaries in `AGENTS.md` throughout.

## Idea to ship

1. **Discover and design — `/grill-with-docs`.** Start here for work in this repository. Read `GLOSSARY.md` and relevant records in `docs/adr/`; resolve terms and durable decisions before implementation. Use `/grill-me` only when there is no repository to leave a paper trail in.
2. **Prototype only when needed.** If a design question needs a runnable answer, `/handoff` to a separate prototype context, use `/prototype` on a `prototype/<name>` branch, then `/handoff` the findings back. Follow the `BRIEF` -> `VERDICT` -> `PROTOTYPE_LEDGER.md` loop in [`docs/prototypes/README.md`](../prototypes/README.md) so non-Git runs in `D:\.116_Ref_Media\prototypes\` consolidate into Git-tracked docs. Keep early experiments under Stage 1 of the project's Gated Hook Ladder.
3. **Choose the build shape.** For work that fits one session, use `/implement`. For multi-session work, use `/to-spec` followed by `/to-tickets`; make tickets self-contained and record blocking edges in GitHub Issues. Work blockers first with `/implement`, or use `/implement-spec` when an agent-led integration across the ready frontier fits the task.
4. **Implement with feedback.** Drive behavior changes with `/tdd` in red-green slices. Apply the project’s CPU-first, sibling-boundary, database-safety, provenance, and path-safety rules. Promote stabilized cross-boundary rules through the Gated Hook Ladder in `AGENTS.md`.
5. **Review and publish.** Run `/code-review` against both project standards and the spec. When preparing a pull request, use `/pr` for its description and evidence.
6. **Close the loop — `/retro`.** Run it in the session being reviewed, before clearing context, and turn environment-level improvements into repo guidance or automated checks.

## Other entry points

- **Incoming issues the user did not create:** `/triage`; do not triage tickets produced by `/to-tickets`.
- **A stubborn failure:** `/diagnosing-bugs`, starting with a tight command that reproduces the failure.
- **A large, unclear effort:** `/wayfinder` to resolve decisions, then `/to-spec` to collapse them into a buildable plan.
- **Codebase upkeep:** `/improve-codebase-architecture`; take a chosen improvement through `/grill-with-docs`.

## Context boundaries

Keep design through `/to-tickets` in one context when possible. Clear between independent tickets; each `/implement` should start with its ticket and relevant project guidance. Use `/handoff` for the prototype detour. Run `/retro` before clearing the session it reviews.
