---
name: Bug report
about: Report a reproducible defect with expected and actual behavior
title: ""
labels: ""
assignees: ""
---

<!--
Bug report.

Title convention: <type>(<scope>): <short imperative summary>
Example: fix(watch): read the registry path used by init

Keep the six sections below. "Context" must contain reproduction steps, expected behavior,
and actual behavior. The other sections keep the report actionable and verifiable.
-->

## Context

<!-- What breaks, for whom, and under which conditions.
     Include: 1) steps to reproduce, 2) expected behavior, 3) actual behavior,
     4) relevant command output or log excerpt with tokens/session IDs removed. -->

1. <step>
2. <step>
3. <step>

## Scope

<!-- What will change to fix this. One bullet per file or behavior. -->

- [ ]

## Out of scope

<!-- What this fix deliberately does not change. -->

-

## Acceptance

<!-- Checkable outcomes. Every item must be verifiable by a command or a concrete inspection. -->

- [ ] Reproduction no longer fails.
- [ ] A regression test covers the failure (or the issue explains why one is not feasible).

## Verification

<!-- Exact commands and expected exit codes. Run them from the repository root. -->

```bash
python -m pytest tools/tests -q
node packages/fleetcord/scripts/build.mjs --check
git diff --check
```

## Related

<!-- Issues, PRs, docs. The closing PR should write `Closes #<this issue>` in its Related section. -->

-
