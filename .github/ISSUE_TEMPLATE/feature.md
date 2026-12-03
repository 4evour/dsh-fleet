---
name: Feature request
about: Propose a scoped change with verifiable acceptance criteria
title: ""
labels: ""
assignees: ""
---

<!--
Feature request / work item.

Title convention: <type>(<scope>): <short imperative summary>
Example: feat(workflow): add sanitized runtime config template

Keep the six sections below. Delete the HTML comments before submitting if you like,
but keep the headings — they are the contract with the PR that closes this issue.
-->

## Context

<!-- Why this work exists: the user problem, current behavior, and impact.
     Link logs, screenshots, or related issues. Do not describe the solution here. -->

## Scope

<!-- What will change. One bullet per file or behavior. Keep it short; no implementation dump. -->

- [ ]

## Out of scope

<!-- What this work deliberately does not do. This prevents scope creep and review surprises. -->

-

## Acceptance

<!-- Checkable outcomes. Every item must be verifiable by a command or a concrete inspection.
     Bad: "validation works". Good: "`fleet_targets.py validate --strict` exits 1 on a missing path". -->

- [ ]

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
