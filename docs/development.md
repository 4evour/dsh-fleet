# Development handbook

This is the operating manual for everyone who changes this repository, including AI agents.
It covers the repository layout, the issue → branch → commit → PR → review → merge → effect
workflow, commit rules, verification commands, PR requirements, release rules, and the
secrets red lines. For the "why a merged change still does not take effect" details, see
[`change-flow.md`](change-flow.md).

> 中文短注：这是给人和 agent 共用的开发手册。最短路径：先读第 2 节红线，再按第 3 节流程走，提交前跑第 4 节命令，PR 按第 5 节填。

## 1. What this repository is

`fleetcord` is a file-contract control plane for long-running coding agents: one commander
session dispatches work to many workers, workers report through task cards, and every
acceptance decision leaves evidence on disk. The CLI reads and writes local files; the DSH
bundle is a thin UI/host layer on top. DSH is the first Runner, not the core.

The codebase has three layers:

| Layer | Responsibility | Lives in |
|---|---|---|
| L1 core | Task cards and state machine, report parsing, event diffs, lifecycle rules, view rendering, storage (atomic write + lock) | `tools/fleetd.py`, `tools/fleet_events.py`, `tools/fleet_lifecycle.py` |
| L2 adapters | Runner, Tracker, Notifier ports. DSH is the first Runner; GitLab is the read-only Tracker. | `tools/fleet_adapters/`, `packages/fleetcord/src/index.ts` |
| L3 surface | CLI argument parsing and `--json` output; browser panel and DSH host routes | `tools/fleetd.py`, `packages/fleetcord/src/client.ts` |

L1 must not know about DSH or GitLab. L2 is the only layer that talks to the outside world.
L3 only parses arguments and renders output.

### Repository map

```text
fleetcord/
├── README.md / INSTALL.md / ARCHITECTURE.md / CONTRIBUTING.md
├── docs/
│   ├── development.md            # this handbook
│   ├── change-flow.md            # issue → evidence-based effect, detailed
│   ├── briefing-commander.md     # single source of truth for the injected briefing
│   ├── fleet-operator-playbook.md
│   └── orchestrator-protocol.md
├── examples/                     # sanitized templates only; never real runtime state
├── packages/fleetcord/           # DSH bundle: host + client + build script + tests
│   ├── src/                      # TypeScript sources (host and client)
│   ├── lib/ , client/            # committed build artifacts loaded by DSH
│   ├── scripts/build.mjs         # briefing generation + compile + --check
│   └── tests/                    # node --test suites
├── tools/
│   ├── fleetd.py                 # CLI: report / brief / overview / next / send / spawn ...
│   ├── fleet_events.py           # value-change → event, cursor persistence
│   ├── fleet_lifecycle.py        # archive / gc / silence rules
│   ├── fleet_targets.py          # validate / init for the local watch registry
│   ├── fleet_adapters/gitlab.py  # read-only Tracker facts
│   └── tests/                    # pytest suites (fixtures only)
└── .github/                      # issue and PR templates
```

Facts that are easy to get wrong:

- `docs/briefing-commander.md` is the only source for the injected briefing.
  `src/briefing.generated.ts` is generated; never edit it by hand.
- `lib/` and `client/` are committed build artifacts. A source change is not complete until
  `node packages/fleetcord/scripts/build.mjs --sync` has regenerated them and they are in the
  same PR (see the build script header for the hot-reload caveat).
- Runtime configuration (`state/fleet_watch/targets.json`, alias tables, logs, `state.json`)
  is local-only. The repository carries only sanitized templates under `examples/`.
- Tests use synthetic fixtures. A test must not depend on a real DSH home, real workspace, or
  a real network endpoint.

## 2. Non-negotiables

1. **Never commit secrets or real runtime state.** Tokens, session IDs, internal hostnames/IPs,
   internal repository paths, real project or MR numbers, real usernames, `.env` files,
   `state/`, `logs/`, `*.jsonl`, and a real `targets.json` stay out of git.
2. **Never commit directly to `main`.** Every change goes through a branch and a PR.
3. **Never rewrite published history and never force-push.** Fix review findings with new
   commits. `git commit --amend` is only acceptable before the commit has been pushed and
   while nobody else is reviewing it.
4. **One logical change per PR.** Do not smuggle in drive-by refactors or formatting noise.
   Split unrelated work into separate commits or separate PRs.
5. **Merging is not shipping.** Run the effect checklist in section 3.7 before calling a
   change done.
6. **npm publication is on hold.** Do not run `npm publish`, create release tags, or draft a
   GitHub release without an explicit maintainer decision.
7. **No new Runner/Tracker implementation in v0.1.** Harden the existing one first.

> 中文短注：不提交真实运行态和密钥；不直接推 main；不改写已推送历史、不强推；一个 PR 只做一件事；合并 ≠ 生效；npm 发布暂缓。

## 3. Workflow: issue → branch → commit → PR → review → merge → effect

### 3.1 Issue

Write the issue before the code unless the change is a typo/comment-only fix. An issue is a
task card: it must be possible to verify it without reading the implementation. Use the
templates in `.github/ISSUE_TEMPLATE/` and keep the six headings:

| Section | Content |
|---|---|
| Context | Why this exists: user problem, current behavior, impact. Link evidence. |
| Scope | What changes, as a short bullet list of files/behaviors. |
| Out of scope | What this change deliberately does not do. |
| Acceptance | Checkable outcomes. Each item verifiable by a command or a concrete inspection. |
| Verification | Exact commands and expected exit codes. |
| Related | Issue/PR/doc links. |

A good acceptance line is "`fleet_targets.py validate --strict` rejects a missing `path` with
exit 1", not "validation is improved". If a small change does not need an issue, say why in
the PR.

### 3.2 Branch

Start from the latest `main`:

```bash
git switch main
git pull --ff-only
git switch -c feat/<short-name>
```

Use `feat/`, `fix/`, `docs/`, `test/`, or `chore/` plus a short English slug. One branch does
one thing. Do not reuse a merged branch.

### 3.3 Commit

Commits follow [Conventional Commits](https://www.conventionalcommits.org/):

```text
type(scope): imperative summary

Why this change is needed and what behavior changes.
Verification: <command> -> exit 0.
```

- Types: `feat`, `fix`, `docs`, `test`, `chore`, `refactor`. Scope is optional but useful
  (`docs(github):`, `fix(watch):`).
- Subject in the imperative mood, no trailing period, ideally ≤ 72 characters.
- Batch by logical unit. Generated artifacts (`lib/`, `client/`,
  `src/briefing.generated.ts`) belong in the same commit as the source that produced them.
- Keep the body focused on *why* and on evidence. Do not paste a diff.
- Stage paths explicitly (`git add docs/development.md`), not `git add .`.
- Do not rewrite history that has been pushed. Do not force-push.

### 3.4 PR

Push normally and open a PR that uses `.github/PULL_REQUEST_TEMPLATE.md`:

```bash
git push -u origin HEAD
```

The PR body must contain `Summary`, `Changes`, `Verification`, `生效清单`, `脱敏检查`, and
`Closes #<issue>` (or `Refs #<issue>` when the PR must not close it). Requirements are in
section 5. The PR title follows the same Conventional Commits form as the main commit and
should describe the whole PR, not the last commit.

### 3.5 Review

A reviewer checks at least:

- the diff matches the issue and contains no unrelated refactor;
- every acceptance item has evidence that can be reproduced;
- tests cover new behavior, or the PR explains why no test is needed;
- commands in the docs actually run;
- no real runtime state, credentials, internal hosts, or internal paths appear in the diff.

Fix findings with additional commits and reply in the PR. Do not force-push over commits a
reviewer is reading.

### 3.6 Merge

Merge only when local verification (or CI) is green. Follow the repository's current merge
style (squash or merge commit); do not change the style in an unrelated PR. Delete the remote
branch after merging. Someone else's approval is required for changes outside your ownership;
the maintainer decides who merges.

### 3.7 Effect: do not stop at merge

| # | What changed | What must happen after merge | Evidence to put in the PR |
|---|---|---|---|
| ① | `tools/` CLI/resident code | Restart the affected resident processes (`watch`, `parse-reports`, ...). Old Python processes do not hot-reload. | New PID, start log, or heartbeat timestamp. |
| ② | `packages/fleetcord/src/**` or `docs/briefing-commander.md` | Run the build check, rebuild the bundle with `--sync`, fully exit and restart DSH. | `--check` output and a screenshot/panel observation after restart. |
| ③ | `examples/targets.example.json` or `tools/fleet_targets.py` | Re-run `init` locally or merge the new defaults into the local `state/fleet_watch/targets.json`; confirm the watcher reads it. | `validate --strict` output and `watch --once --json` workspace count. |
| ④ | Webhook / external review bot wiring | Deploy the service or update the webhook, then send one real callback. | Callback log or delivery record. |

**Fleet panel document links (T229).** Clicking `state/**/*.md` or `docs/*.md` inside the
Fleet panel used to end in the host error `sidebarRight: no session surface is mounted`:
Fleet is a main panel, so the host right sidebar has no on-screen session and its
`openResource()` throws before any preview opens. The client now checks
`sidebarRight.screen()` at click time:

- a surface mounted for the clicked session → the click is not intercepted; the host's
  native preview keeps its behavior;
- no surface (the normal main-panel layout, including single-column windows) → Fleet opens
  its own preview drawer through `GET /api/file?path=…`: Markdown is rendered, images are
  inlined, and other types get a file-route link plus 「复制路径」 for the absolute path.

This lives in `packages/fleetcord/src/client.ts` and the committed `client/client.js`.
After changing it run `node packages/fleetcord/scripts/build.mjs --sync`, then **fully quit
and restart DSH**: a page refresh only helps when the host re-reads the bundle from disk,
and never for the profile's copied `node_modules/fleetcord`. Verify by clicking one
`docs/*.md` link inside the panel after the restart — the drawer must appear, and the
`no session surface` dialog must not.

Docs-, test-, and comment-only changes still need all four boxes answered; mark them
"not applicable" and say why. `init` refuses to overwrite an existing local registry; use
`--force` only when a reset is intended.

> 中文短注：合并后按四类改动执行：重启常驻进程 / 重建 bundle 并重启 DSH / 本机重新 init 或手改 targets / 部署 webhook 并真实回调。纯文档改动四项都写「不涉及」并说明原因。

## 4. Verification commands

Run from the repository root before committing:

```bash
# Python core and CLI tests (fixtures only; no network)
python -m pytest tools/tests -q

# Bundle tests (node --test)
npm run test:bundle

# Build check: regenerates the briefing and compiles both halves into temp dirs,
# then compares byte-for-byte with the committed artifacts
node packages/fleetcord/scripts/build.mjs --check
# From the repository root, `node scripts/build.mjs --check` forwards to the same script.
# `npm run check:bundle` is the npm alias for it.

# Whitespace / conflict-marker check
git diff --check

# Runtime config template (placeholders produce warnings, exit code stays 0)
python tools/fleet_targets.py validate examples/targets.example.json --json

# Compile check when touching Python entry points
python -m py_compile tools/fleetd.py tools/fleet_events.py tools/fleet_lifecycle.py \
  tools/fleet_targets.py tools/fleet_adapters/gitlab.py
```

Exit code 0 means pass. For docs-only changes, pytest and the build check are still cheap —
run them. If a command is not applicable, write "not applicable" and why in the PR rather
than silently omitting it. Never report "verified" without the command and its result.

Sanitization scan over the PR diff (no output = clean; `grep` exits 1 when it finds nothing):

```bash
git diff main...HEAD | grep -nEi \
  'glpat-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|BEGIN [A-Z ]*PRIVATE KEY'
git diff main...HEAD | grep -nEi \
  '([0-9]{1,3}\.){3}[0-9]{1,3}|[A-Za-z0-9-]+\.(corp|internal|local)|/Users/|[A-Z]:\\Users\\'
git diff main...HEAD | grep -nE 'session-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
```

Synthetic placeholders are allowed and expected: `session-00000000-0000-0000-0000-000000000000`,
`acme/web`, `12`, `<absolute-path-to-workspace>`, `gitlab.example.com`. Add the patterns that
match your environment; a clean scan is necessary but not sufficient — also read the diff.

> 中文短注：提交前至少跑 pytest、node --test、build --check、git diff --check、模板 validate，再做一次脱敏 grep；命令和退出码写进 PR。

## 5. PR template fields

| Field | What to write |
|---|---|
| Summary | 2–4 sentences: what changed, why, and the user-visible effect. |
| Changes | One bullet per changed file (or per tightly related group), with the behavior, not just the path. Include deleted files and generated artifacts. |
| Verification | A table or list of every command plus its actual result/exit code. Include the sanitization scan result. |
| 生效清单 | Answer all four areas from section 3.7: 涉及 with evidence, or 不涉及 with a reason. |
| 脱敏检查 | Confirm no tokens, session IDs, internal hosts/paths, real project numbers, real usernames, or key-shaped strings; mention the scan command. |
| Related | `Closes #N` for the linked issue, plus related PRs/docs. |

The PR body is the reviewer's interface. A reviewer should not need to open a terminal to
understand what changed and how it was verified.

## 6. Release notes

- Current version: `0.1.0` (root `package.json` and `packages/fleetcord/package.json`).
- The bundle is consumed through a DSH profile using a `file:` dependency
  (`examples/profile.package.json`) and the committed `lib/` + `client/` artifacts. It is not
  loaded from npm.
- **npm publishing is on hold.** Do not publish, tag, or draft a release without an explicit
  maintainer decision. When publishing is enabled, bump both `package.json` versions in the
  same PR, rebuild with `--sync`, verify the packed file list (`npm pack --dry-run`), and
  document the upgrade path for profile users.
- A release note must repeat the effect checklist: CLI users restart resident processes,
  bundle users rebuild and restart DSH, runtime-config users re-validate their local registry.

## 7. Sensitive information red lines

Never commit or paste into an issue/PR:

- tokens, API keys, passwords, private key files, `.env` contents, credential URLs;
- real DSH session UUIDs or worker session IDs;
- real `targets.json`, `state.json`, event ledgers, logs, or `*.jsonl` files;
- internal hostnames, domains, IP addresses, VPN names, or internal GitLab/GitHub URLs;
- real local repository paths (absolute paths under a user's home directory or a Windows
  drive), real usernames, real project IDs, requirement IDs, or MR numbers;
- screenshots that show any of the above.

Use synthetic placeholders only. The example files show the accepted style. If a credential
leaks, rotate it first; do not open a public issue describing it. Tell the maintainer
privately and let them decide how to handle history.

> 中文短注：token、真实 session id、内网地址/路径、真实项目号、用户名、日志和 targets.json 都不进仓库；示例只用合成占位符；泄露先轮换再私下联系维护者。

## 8. Writing task cards for AI agents

An agent task is a contract, not a chat message. A good card is self-contained, names exact
paths, and defines verifiable acceptance. Use this skeleton:

```markdown
Role: <who the agent is, e.g. docs maintainer for this repo>
Objective: <one sentence with the end state>

Repository / base: 4evour/fleetcord, branch <base>; work on a new branch <name>.
Context: <why, current behavior, links to issues/docs>

Scope (in):
- <file/behavior 1>
- <file/behavior 2>

Out of scope:
- <what not to touch>

Acceptance (must all pass):
- [ ] <verifiable outcome 1>
- [ ] <verifiable outcome 2>

Verification (run and report exact results):
- `python -m pytest tools/tests -q`
- `node packages/fleetcord/scripts/build.mjs --check`
- `git diff --check`

Constraints:
- Do not commit to main; do not force-push; do not merge the PR.
- No secrets, real session IDs, internal hosts/paths, or real runtime state.
- Keep the diff limited to the scope above.

Deliverable:
- Branch pushed, PR opened/updated, and a report with commit hashes, PR URL,
  commands run, exit codes, and any residual risk.
```

Example (docs-only):

```markdown
Objective: Add docs/development.md so a new contributor can go from issue to verified effect.

Scope (in):
- docs/development.md: repo map, workflow, commit rules, verification, PR fields,
  release rules, secrets red lines, agent task example.

Out of scope:
- Changing runtime behavior, tools/, or the bundle.

Acceptance:
- [ ] The document covers every section listed above.
- [ ] Every command in it runs from the repo root.
- [ ] No real paths, hosts, credentials, or session IDs appear.

Verification:
- `node packages/fleetcord/scripts/build.mjs --check` -> exit 0
- `git diff --check` -> exit 0
```

Rules for task authors:

- Acceptance items must be checkable by someone who did not write the code.
- Give exact commands and expected exit codes; "make it work" is not acceptance.
- State what must *not* change (main, other branches, local runtime config, generated files).
- Ask for evidence: commit hash, PR URL, command output, screenshots for UI changes.
- For long tasks, ask for one branch and logically batched commits, not one giant commit.
- Do not paste credentials into the task text; reference the environment variable or secret
  store instead.

> 中文短注：给 agent 的任务卡要自包含：目标、仓库/分支、范围、非范围、可勾选验收、验证命令、约束、交付物（commit hash / PR 链接 / 命令结果）。不要只写「优化一下」。

## 9. Pre-review checklist

- [ ] The diff matches the issue and contains no unrelated changes.
- [ ] Commits are logically batched and follow Conventional Commits.
- [ ] `python -m pytest tools/tests -q` exits 0.
- [ ] `npm run test:bundle` exits 0 when the bundle or its tests changed.
- [ ] `node packages/fleetcord/scripts/build.mjs --check` exits 0.
- [ ] `git diff --check` exits 0.
- [ ] The runtime config template still validates.
- [ ] The diff contains no secrets, real session IDs, internal hosts/paths, or runtime state.
- [ ] The PR body answers Summary / Changes / Verification / 生效清单 / 脱敏检查 / Closes.
- [ ] The effect checklist is answered for all four areas.
