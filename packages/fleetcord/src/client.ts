/**
 * dsh-fleet — CLIENT half (browser side).
 *
 * One resident main panel: left = sessions (the "fleet"), center = the host's
 * own conversation surface (Factory), so there is exactly one input box and the
 * user only talks to the orchestrator session.
 *
 * Clicking a session opens it natively and re-enters the panel so the Factory
 * follows the newly-current session. A true side-by-side worker pane waits for
 * the host-surface experiment (structure B').
 *
 * Compiled as a SCRIPT: the lazy-CJS factory supplies module/exports/require.
 */
declare const module: { exports: Record<string, unknown> }
declare const exports: Record<string, unknown>
declare const require: (id: string) => unknown

const React: any = require('react')
const h = React.createElement

const PLUGIN_NAME = 'fleetcord'
const PANEL_KEY = 'fleet'
const ROW_ID = 'fleet'
const SELECTED_KEY = 'dsh-fleet:selected'
const inject = ['slots', 'layout', 'sessions']

interface SessionSummary {
  id: string
  cwd?: string
  displayTitle?: string
  running?: boolean
  pendingInteraction?: unknown
  origin?: string
  parentId?: string
  updatedAt?: number
}

interface SessionListSnapshot {
  byId: Record<string, SessionSummary>
}

interface SessionReference {
  release?(): void
}

interface FleetTask {
  id: string
  title: string
  workspace: string
  workerSessionId: string
  reporterSessionId?: string
  status: string
  round: number
  updatedAt: string
  /** Durable archive flag written by the host timer / `fleetd archive`. */
  archivedAt?: string
  /** Card contract (fleetd report): who owns the next step + what happens next. */
  owner?: string
  next_action?: string
  /** External objects (`mr=…` / `branch=…` / `head=…` / `worker=…`, two shapes). */
  objects?: unknown
  /** gc mark: worker idle + no external movement for the stale window. */
  stale?: boolean
  staleSince?: string
  staleReason?: string
  /** Set by gc when the recorded git head/branch no longer matches the workspace. */
  objectsChangedAt?: string
  objectsObserved?: string
  /** Last observed activity (worker log or report); falls back to updatedAt. */
  lastActivityAt?: string
  /** Optional explicit executor; absent means "derive from worker/reporter". */
  executor?: 'worker' | 'commander' | 'unassigned'
  /** Only readonly/firefight render a badge; absent or `none` renders nothing. */
  exception?: 'readonly' | 'firefight' | 'none'
  note?: string
  /** Two stored shapes: `["path"]` and `[{path, recordedAt}]`. */
  evidence?: unknown
  source?: string
  acceptance?: { passed: number; failed: number }
  /** fleetd extras (source/reportedAt/note/evidence/…) are passed through untouched. */
  [key: string]: unknown
}

interface SubagentAddress {
  parentSessionId: string
  childSessionId: string
  mode: 'one-shot' | 'continuable' | 'unknown'
}

/** R1: one open item from the host's /fleet/api/pending summary. */
interface PendingItem {
  key: string
  kind: string
  taskId: string
  round: number
  reason: string
  title?: string
  status?: string
  sessionId?: string
  ageMinutes?: number
  updatedAt?: string
  at?: string
}

interface SessionsService {
  list: {
    getSnapshot(): SessionListSnapshot
    subscribe(listener: () => void): () => void
  }
  open?(id: string): void
  openSubagent?(address: SubagentAddress): void
  refreshSubagents?(parentSessionId: string): Promise<void>
  binding?(id: string): unknown
  subagentAddress?(id: string): SubagentAddress | undefined
  retain?(target: string | SubagentAddress, options?: { source?: string; signal?: AbortSignal }): SessionReference
}

interface LayoutService {
  selectPanel(id: string | null): void
  toggleSidebar?(): void
}

interface UiWorkspaceService {
  openSession?(target: string): unknown
}

interface SidebarRightService {
  openResource?(address: string, options?: Record<string, unknown>): unknown
  /** The on-screen session and its adopted surface; undefined when none is mounted. */
  screen?(): { sessionId?: string; surface?: unknown } | undefined
}

interface ClientContext {
  get?(name: string): unknown
  effect(callback: () => unknown, label: string): void
  layout: LayoutService
  sessions: SessionsService
  slots: {
    register(options: Record<string, unknown>, component: unknown): unknown
    inject(slot: string, callback: () => unknown): void
  }
}

interface PanelProps {
  sessionId?: string
  renderSlot?: (name: string, owner?: Record<string, unknown>, options?: Record<string, unknown>) => unknown
  renderFactorySlot?: (name: string, owner?: Record<string, unknown>, options?: Record<string, unknown>) => unknown
  /** Materialized only when the panel's registration declares session children. */
  SessionProvider?: any
}

const ctxRef: { current: ClientContext | undefined } = { current: undefined }

/**
 * Visible build tag. Bump it on every client change: if the badge changes after
 * a plain page refresh then the host serves client bundles from disk (refresh is
 * enough); if it does not, only a DSH restart reloads them.
 */
const CLIENT_BUILD_TAG = 'b1245'

const FLEET_CSS = `
.fleet-root {
  --f-bg: oklch(0.97 0.005 260);
  --f-fg: oklch(0.18 0.02 260);
  --f-card: oklch(1 0 0);
  --f-muted: oklch(0.92 0.01 260);
  --f-muted-fg: oklch(0.40 0.02 260);
  /* Prefer the host border token so Fleet separators match the shell weight/color; fall back to the old tone. */
  --f-border: var(--dsw-alias-border-l2, oklch(0.88 0.01 260));
  --f-primary: oklch(0.50 0.25 280);
  --f-success: oklch(0.45 0.20 150);
  --f-warning: oklch(0.55 0.18 85);
  --f-danger: oklch(0.50 0.25 25);
  --f-bg-tasks: oklch(0.962 0.006 260);
  --fleet-left-w: 280px;
  --fleet-right-w: 420px;
  display: grid;
  position: relative;
  grid-template-columns: var(--fleet-left-w) minmax(0, 1fr);
  grid-template-rows: minmax(0, 1fr);
  height: 100%;
  min-height: 0;
  background: var(--f-bg);
  color: var(--f-fg);
  font: 13px/1.5 "Inter", "Segoe UI", system-ui, sans-serif;
}
.fleet-root[data-detail="open"] { grid-template-columns: var(--fleet-left-w) minmax(380px, 1fr) var(--fleet-right-w); }
/* Fleet draws its own columns inside the host main slot; without this scoped
   rule a host theme that does not set a global box-sizing makes cards/badges
   overflow their grid tracks by 1px, which reads as a misaligned border. */
.fleet-root, .fleet-root * { box-sizing: border-box; }
@media (prefers-color-scheme: dark) {
  .fleet-root {
    --f-bg: oklch(0.15 0.02 260);
    --f-fg: oklch(0.90 0.01 260);
    --f-card: oklch(0.22 0.02 260);
    --f-muted: oklch(0.26 0.02 260);
    --f-muted-fg: oklch(0.72 0.02 260);
    --f-border: var(--dsw-alias-border-l2, oklch(0.35 0.02 260));
    --f-primary: oklch(0.75 0.18 280);
    --f-success: oklch(0.72 0.17 150);
    --f-warning: oklch(0.75 0.15 85);
    --f-danger: oklch(0.65 0.20 25);
    --f-bg-tasks: color-mix(in oklab, var(--f-bg) 55%, var(--f-card));
  }
}
.fleet-col { min-width: 0; min-height: 0; display: flex; flex-direction: column; overflow: hidden; }
.fleet-splitter { position: absolute; top: 0; bottom: 0; width: 9px; margin-left: -4px; cursor: col-resize; z-index: 7; touch-action: none; }
.fleet-splitter::after { content: ""; position: absolute; top: 0; bottom: 0; left: 4px; width: 1px; background: transparent; transition: background .12s ease; }
/* The left handle sits at x = --fleet-left-w with margin-left: -4px, so ::after
   left: 4px lands on [W, W+1) — one pixel right of the column's right edge line
   (which is the last pixel of the left track). left: 3px puts the hover/drag
   line exactly on the border instead of drawing a second line beside it. The
   right handle is anchored from the right edge and already aligns at 4px. */
.fleet-splitter[data-side="left"]::after { left: 3px; }
.fleet-splitter:hover::after, .fleet-splitter[data-dragging="true"]::after { background: var(--f-primary); opacity: .65; }
/* Draw the column separators with inset shadows instead of borders: borders
   participate in the track's content box and can shift by 1px against the host
   sidebar's own border, while an inset shadow never changes layout. */
.fleet-left { background: var(--f-bg-tasks); box-shadow: inset -1px 0 0 var(--f-border); }
/* One header baseline for all three columns: the audit screenshot showed the
   host nav rule at y=100, Fleet's center-head rule at y=96 and no rule at all
   under the left head — adjacent column separators must share one height. */
.fleet-root { --fleet-head-h: 40px; }
.fleet-head, .fleet-center-head, .fleet-right-head {
  flex: none; box-sizing: border-box; height: var(--fleet-head-h);
  border-bottom: 1px solid var(--f-border);
}
.fleet-head { display: flex; align-items: center; gap: 8px; padding: 0 12px; }
.fleet-head h2 { margin: 0; font-size: 13px; font-weight: 650; letter-spacing: .2px; }
.fleet-head .f-count { color: var(--f-muted-fg); font-weight: 500; }
.fleet-head .f-spacer { flex: 1; }
.fleet-filters { display: flex; gap: 4px; padding: 0 10px 9px; }
.fleet-filter { flex: 1; padding: 4px 0; text-align: center; font-size: 11px; border: 0; border-radius: 7px; color: var(--f-muted-fg); background: transparent; cursor: pointer; }
.fleet-filter:hover { background: var(--f-muted); }
.fleet-filter[data-on="true"] { background: var(--f-card); color: var(--f-fg); box-shadow: inset 0 0 0 1px var(--f-border); }
.fleet-scroll { flex: 1 1 auto; min-height: 0; overflow: auto; padding: 2px 8px 12px; }
.fleet-group-title { display: flex; align-items: center; gap: 6px; margin: 12px 4px 6px; font-size: 10px; letter-spacing: .4px; text-transform: uppercase; color: var(--f-muted-fg); }
.fleet-group-title .path { font-family: "Geist Mono", Consolas, monospace; text-transform: none; letter-spacing: 0; font-size: 10px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fleet-group-title .n { margin-left: auto; background: var(--f-muted); border-radius: 999px; padding: 1px 6px; font-size: 9px; }
.fleet-card { position: relative; display: block; width: 100%; text-align: left; padding: 9px 9px 8px; margin-bottom: 5px; border-radius: 10px; border: 1px solid transparent; background: transparent; cursor: pointer; color: inherit; }
.fleet-card:hover { background: color-mix(in oklab, var(--f-card) 70%, transparent); }
.fleet-card[data-selected="true"] { background: var(--f-card); border-color: color-mix(in oklab, var(--f-primary) 30%, var(--f-border)); box-shadow: 0 0 0 1px color-mix(in oklab, var(--f-primary) 8%, transparent), 0 8px 22px rgba(0,0,0,.06); }
.fleet-card::before { content: ""; position: absolute; left: -1px; top: 11px; bottom: 11px; width: 2px; border-radius: 2px; background: transparent; }
.fleet-card[data-selected="true"]::before { background: var(--f-primary); }
.fleet-card-top { display: flex; align-items: center; gap: 7px; }
.fleet-dot { width: 7px; height: 7px; border-radius: 50%; flex: none; }
.fleet-dot[data-state="running"] { background: var(--f-success); box-shadow: 0 0 0 3px color-mix(in oklab, var(--f-success) 16%, transparent); }
.fleet-dot[data-state="pending"] { background: var(--f-warning); box-shadow: 0 0 0 3px color-mix(in oklab, var(--f-warning) 16%, transparent); }
.fleet-dot[data-state="idle"] { background: var(--f-muted-fg); }
.fleet-title { flex: 1; min-width: 0; font-size: 12.5px; font-weight: 550; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fleet-time { font-size: 10px; color: var(--f-muted-fg); font-variant-numeric: tabular-nums; }
.fleet-pin { flex: none; width: 18px; height: 18px; padding: 0; border-radius: 5px; border: 1px solid transparent; background: transparent; color: var(--f-muted-fg); font-size: 10px; line-height: 1; cursor: pointer; }
.fleet-pin:hover { color: color-mix(in oklab, var(--f-primary) 70%, var(--f-fg)); border-color: color-mix(in oklab, var(--f-primary) 35%, transparent); background: color-mix(in oklab, var(--f-primary) 12%, transparent); }
.fleet-remove { flex: none; width: 18px; height: 18px; padding: 0; border-radius: 5px; border: 1px solid transparent; background: transparent; color: var(--f-muted-fg); font-size: 12px; line-height: 1; cursor: pointer; opacity: .55; transition: opacity .12s ease, color .12s ease; }
.fleet-card:hover .fleet-remove, .fleet-card:focus-within .fleet-remove { opacity: 1; }
.fleet-remove:hover { opacity: 1; color: var(--f-danger); border-color: color-mix(in oklab, var(--f-danger) 40%, transparent); background: color-mix(in oklab, var(--f-danger) 12%, transparent); }
.fleet-hidden-bar { flex: none; display: flex; align-items: center; gap: 8px; padding: 7px 10px; border-top: 1px solid var(--f-border); font-size: 10.5px; color: var(--f-muted-fg); }
.fleet-hidden-bar > span { flex: 1; min-width: 0; }
.fleet-meta { display: flex; gap: 6px; align-items: center; margin-top: 3px; padding-left: 14px; font-size: 10.5px; color: var(--f-muted-fg); }
.fleet-badge { font-size: 10px; padding: 1px 6px; border-radius: 5px; }
.fleet-badge[data-kind="pending"] { color: var(--f-warning); background: color-mix(in oklab, var(--f-warning) 14%, transparent); }
.fleet-badge[data-kind="running"] { color: var(--f-success); background: color-mix(in oklab, var(--f-success) 12%, transparent); }
.fleet-foot { flex: none; padding: 8px 12px; border-top: 1px solid var(--f-border); font-size: 10.5px; color: var(--f-muted-fg); }
.fleet-center { background: color-mix(in oklab, var(--f-bg) 80%, transparent); }
.fleet-center-head { display: flex; align-items: center; gap: 8px; padding: 0 14px; }
.fleet-center-head h2 { margin: 0; font-size: 13.5px; font-weight: 650; }
.fleet-pill { margin-left: auto; font-size: 10px; color: var(--f-muted-fg); border: 1px solid var(--f-border); border-radius: 999px; padding: 2px 8px; }
.fleet-start { flex: none; margin-left: 6px; padding: 4px 10px; border-radius: 8px; font-size: 11px; font-weight: 600; cursor: pointer; color: color-mix(in oklab, var(--f-primary) 60%, var(--f-fg)); background: color-mix(in oklab, var(--f-primary) 16%, transparent); border: 1px solid color-mix(in oklab, var(--f-primary) 40%, transparent); }
.fleet-start:hover { background: color-mix(in oklab, var(--f-primary) 24%, transparent); }
.fleet-start[data-state="ok"] { color: var(--f-success); border-color: color-mix(in oklab, var(--f-success) 40%, transparent); background: color-mix(in oklab, var(--f-success) 12%, transparent); }
.fleet-start[data-state="error"] { color: var(--f-danger); border-color: color-mix(in oklab, var(--f-danger) 40%, transparent); background: color-mix(in oklab, var(--f-danger) 10%, transparent); }
.fleet-start-msg { flex: none; font-size: 10px; color: var(--f-danger); }
/* R1/R3/R5: command-center pinned reminder. Suppressed/undelivered items must
   be visible without opening a log; it sits above the task list. */
.fleet-pinned { margin: 8px 10px 0; padding: 8px 10px; border-radius: 9px; border: 1px solid color-mix(in oklab, var(--f-warning) 45%, transparent); background: color-mix(in oklab, var(--f-warning) 10%, transparent); }
.fleet-pinned-head { display: flex; align-items: center; gap: 6px; font-size: 11px; font-weight: 650; color: var(--f-warning); }
.fleet-pinned-item { display: flex; gap: 6px; margin-top: 4px; font-size: 10.5px; color: var(--f-fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fleet-pinned-more { margin-top: 3px; font-size: 10px; color: var(--f-muted-fg); }
.fleet-native { flex: 1 1 auto; min-height: 0; overflow: hidden; }
.fleet-right { box-shadow: inset 1px 0 0 var(--f-border); background: var(--f-bg-tasks); }
.fleet-right-tabs { display: flex; gap: 4px; flex: none; }
.fleet-novel { display: flex; flex-direction: column; gap: 8px; padding: 16px 22px 24px; flex: 1 1 auto; min-height: 0; overflow-y: auto; overflow-x: hidden; }
.fleet-novel-nav { display: flex; align-items: center; gap: 8px; }
.fleet-novel-pos { font-size: 13px; color: var(--f-muted-fg); flex: 1; text-align: center; }
.fleet-novel-title { font-size: 16px; font-weight: 650; line-height: 1.6; padding: 2px 2px 0; }
.fleet-novel-body { font-size: 15.5px; line-height: 2.05; letter-spacing: 0.2px; padding: 0 2px; }
.fleet-novel-body p { margin: 0 0 14px; text-indent: 2em; }
.fleet-novel-filter { width: 100%; box-sizing: border-box; padding: 8px 10px; font-size: 14px; border-radius: 8px; border: 1px solid var(--f-border); background: var(--f-bg); color: inherit; }
.fleet-novel > * { flex: 0 0 auto; }
.fleet-novel-list { display: flex; flex-direction: column; gap: 4px; }\n.fleet-novel-list > * { flex: none; }
.fleet-novel-item { text-align: left; padding: 8px 10px; font-size: 14px; line-height: 1.5; border: 0; border-radius: 5px; background: transparent; color: inherit; cursor: pointer; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fleet-novel-item:hover { background: color-mix(in oklab, var(--f-muted-fg) 12%, transparent); }
.fleet-novel-item[data-on="true"] { background: color-mix(in oklab, var(--f-accent, #4f7cff) 18%, transparent); font-weight: 650; }
.fleet-right-head { display: flex; align-items: center; gap: 8px; padding: 0 12px; }
.fleet-right-title { flex: 1; min-width: 0; font-size: 12.5px; font-weight: 650; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fleet-right-meta { flex: none; padding: 5px 12px; font-size: 10px; color: var(--f-muted-fg); border-bottom: 1px solid var(--f-border); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fleet-right-body { flex: 1 1 auto; min-height: 0; overflow: hidden; display: flex; flex-direction: column; }
.fleet-right-body > * { min-height: 0; }
.fleet-close { flex: none; width: 26px; height: 26px; border: 0; border-radius: 7px; background: transparent; color: var(--f-muted-fg); cursor: pointer; font-size: 15px; line-height: 1; }
.fleet-close:hover { background: var(--f-muted); color: var(--f-fg); }
.fleet-warn { margin: 14px; padding: 12px; border: 1px solid color-mix(in oklab, var(--f-warning) 40%, transparent); background: color-mix(in oklab, var(--f-warning) 10%, transparent); border-radius: 10px; font-size: 12px; color: var(--f-fg); white-space: pre-wrap; }
.fleet-empty { padding: 16px; color: var(--f-muted-fg); font-size: 12px; }
.fleet-seg { display: flex; gap: 4px; padding: 0 10px 9px; }
.fleet-task { display: block; width: 100%; text-align: left; padding: 8px 9px; margin-bottom: 5px; border-radius: 10px; border: 1px solid var(--f-border); background: var(--f-card); color: inherit; cursor: pointer; }
.fleet-task:hover { border-color: color-mix(in oklab, var(--f-primary) 35%, var(--f-border)); }
.fleet-task-top { display: flex; align-items: center; gap: 6px; }
.fleet-task-id { flex: none; font-family: "Geist Mono", Consolas, monospace; font-size: 10px; color: var(--f-muted-fg); }
.fleet-task-title { flex: 1; min-width: 0; font-size: 12px; font-weight: 550; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fleet-task-x { flex: none; width: 16px; height: 16px; padding: 0; border-radius: 4px; border: 1px solid transparent; background: transparent; color: var(--f-muted-fg); font-size: 11px; line-height: 1; cursor: pointer; opacity: .55; }
.fleet-task:hover .fleet-task-x, .fleet-task:focus-within .fleet-task-x { opacity: 1; }
.fleet-task-x:hover { color: var(--f-danger); border-color: color-mix(in oklab, var(--f-danger) 40%, transparent); background: color-mix(in oklab, var(--f-danger) 12%, transparent); }
.fleet-task-meta { display: flex; gap: 8px; margin-top: 3px; padding-left: 2px; font-size: 10px; color: var(--f-muted-fg); }
.fleet-badge[data-kind="passed"] { color: var(--f-success); background: color-mix(in oklab, var(--f-success) 12%, transparent); }
.fleet-badge[data-kind="failed"] { color: var(--f-danger); background: color-mix(in oklab, var(--f-danger) 12%, transparent); }
.fleet-badge[data-kind="rework"] { color: var(--f-warning); background: color-mix(in oklab, var(--f-warning) 14%, transparent); }
.fleet-badge[data-kind="needs_decision"] { color: var(--f-warning); background: color-mix(in oklab, var(--f-warning) 18%, transparent); }
.fleet-badge[data-kind="blocked"] { color: var(--f-danger); background: color-mix(in oklab, var(--f-danger) 14%, transparent); }
.fleet-badge[data-kind="running"], .fleet-badge[data-kind="verifying"] { color: var(--f-primary); background: color-mix(in oklab, var(--f-primary) 12%, transparent); }
.fleet-badge[data-kind="paused"] { color: var(--f-muted-fg); background: color-mix(in oklab, var(--f-muted-fg) 14%, transparent); }
/* N8: card metadata (executor/exception/evidence/source) + archived cards. */
.fleet-task-meta { flex-wrap: wrap; row-gap: 3px; }
.fleet-task[data-archived="true"] { opacity: .62; }
.fleet-task[data-archived="true"]:hover, .fleet-task[data-archived="true"]:focus-visible { opacity: 1; }
.fleet-task-note { display: block; margin-top: 2px; padding-left: 2px; font-size: 10px; color: var(--f-muted-fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fleet-badge[data-kind="executor"] { color: var(--f-muted-fg); background: var(--f-muted); }
.fleet-badge[data-kind="executor"][data-executor="worker"] { color: var(--f-primary); background: color-mix(in oklab, var(--f-primary) 10%, transparent); }
.fleet-badge[data-kind="exception"][data-value="readonly"] { color: var(--f-warning); background: color-mix(in oklab, var(--f-warning) 14%, transparent); }
.fleet-badge[data-kind="exception"][data-value="firefight"] { color: var(--f-danger); background: color-mix(in oklab, var(--f-danger) 14%, transparent); }
.fleet-badge[data-kind="exception"][data-value="none"] { color: var(--f-muted-fg); background: var(--f-muted); }
.fleet-badge[data-kind="evidence"] { color: var(--f-muted-fg); background: var(--f-muted); }
.fleet-badge[data-kind="source"] { color: var(--f-muted-fg); border: 1px solid var(--f-border); }
.fleet-badge[data-kind="archived"] { color: var(--f-muted-fg); background: var(--f-muted); }
/* Lifecycle groups (T180): 正在跑 / 待我决策 / 疑似卡住 / 已完成(今日) / 归档. */
.fleet-task-groups { display: flex; flex-direction: column; gap: 2px; }
.fleet-task-group { margin-bottom: 2px; }
.fleet-group-head { display: flex; align-items: center; gap: 6px; margin: 10px 4px 5px; font-size: 10.5px; font-weight: 650; letter-spacing: .3px; color: var(--f-muted-fg); cursor: default; }
.fleet-group-head .fleet-group-n, .fleet-group-head .n { margin-left: auto; background: var(--f-muted); border-radius: 999px; padding: 1px 7px; font-size: 9px; font-variant-numeric: tabular-nums; }
details.fleet-task-group > summary.fleet-group-head { cursor: pointer; list-style: none; }
details.fleet-task-group > summary.fleet-group-head::-webkit-details-marker { display: none; }
details.fleet-task-group > summary.fleet-group-head::before { content: "\\25B8"; font-size: 9px; opacity: .7; }
details.fleet-task-group[open] > summary.fleet-group-head::before { content: "\\25BE"; }
.fleet-task-group[data-group="stale"] .fleet-group-head { color: var(--f-warning); }
.fleet-task-group[data-group="stale"] .fleet-task { border-color: color-mix(in oklab, var(--f-warning) 32%, var(--f-border)); }
.fleet-task-next { display: block; margin-top: 3px; padding-left: 2px; font-size: 10.5px; color: color-mix(in oklab, var(--f-primary) 55%, var(--f-fg)); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fleet-task-next[data-missing="true"] { color: var(--f-warning); font-style: italic; }
.fleet-badge[data-kind="stale"] { color: var(--f-warning); background: color-mix(in oklab, var(--f-warning) 16%, transparent); }
.fleet-badge[data-kind="owner"] { color: var(--f-fg); background: var(--f-muted); }
.fleet-badge[data-kind="objects"] { color: var(--f-muted-fg); border: 1px solid var(--f-border); }
.fleet-group-summary { align-items: center; gap: 6px; }
.fleet-group-summary-text { flex: 1 1 auto; min-width: 0; font-size: 10px; color: var(--f-muted-fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fleet-group-summary .fleet-filter { flex: 0 0 auto; padding: 3px 8px; }
.fleet-task[data-stale="true"] { border-style: dashed; }
.fleet-preview-mask { position: absolute; inset: 0; z-index: 40; display: flex; align-items: center; justify-content: center; padding: 24px; background: color-mix(in oklab, var(--f-bg) 30%, rgba(4,6,14,.45)); }
.fleet-preview-panel { display: flex; flex-direction: column; width: min(960px, 94%); height: min(780px, 90%); background: var(--f-card); border: 1px solid var(--f-border); border-radius: 12px; overflow: hidden; box-shadow: 0 24px 64px rgba(0,0,0,.32); }
.fleet-preview-head { flex: none; display: flex; align-items: center; gap: 8px; padding: 10px 12px; border-bottom: 1px solid var(--f-border); }
.fleet-preview-name { flex: none; max-width: 40%; font-size: 12.5px; font-weight: 650; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fleet-preview-path { flex: 1; min-width: 0; font-family: "Geist Mono", Consolas, monospace; font-size: 10.5px; color: var(--f-muted-fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fleet-preview-btn { flex: none; padding: 3px 9px; border-radius: 7px; border: 1px solid var(--f-border); background: transparent; color: var(--f-fg); font-size: 11px; cursor: pointer; }
.fleet-preview-btn:hover { background: var(--f-muted); }
.fleet-preview-body { flex: 1 1 auto; min-height: 0; overflow: auto; padding: 12px 14px; background: var(--f-bg); }
.fleet-preview-text { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; font: 12px/1.55 "Geist Mono", Consolas, monospace; color: var(--f-fg); }
.fleet-preview-image { display: block; max-width: 100%; max-height: 100%; margin: 0 auto; }
.fleet-preview-msg { font-size: 12px; color: var(--f-muted-fg); line-height: 1.7; }
.fleet-preview-link { color: var(--f-primary); text-decoration: underline; word-break: break-all; }
.fleet-preview-md { font-size: 13px; line-height: 1.65; color: var(--f-fg); overflow-wrap: anywhere; }
.fleet-preview-md h1, .fleet-preview-md h2, .fleet-preview-md h3, .fleet-preview-md h4, .fleet-preview-md h5, .fleet-preview-md h6 { margin: 14px 0 8px; line-height: 1.3; font-weight: 650; }
.fleet-preview-md h1 { font-size: 19px; }
.fleet-preview-md h2 { font-size: 17px; }
.fleet-preview-md h3 { font-size: 15px; }
.fleet-preview-md p { margin: 8px 0; }
.fleet-preview-md ul, .fleet-preview-md ol { margin: 8px 0; padding-left: 22px; }
.fleet-preview-md li { margin: 2px 0; }
.fleet-preview-md code { font-family: "Geist Mono", Consolas, monospace; font-size: 11.5px; background: var(--f-muted); padding: 1px 4px; border-radius: 4px; }
.fleet-preview-md pre { margin: 10px 0; padding: 10px 12px; background: var(--f-muted); border-radius: 8px; overflow: auto; }
.fleet-preview-md pre code { background: transparent; padding: 0; }
.fleet-preview-md blockquote { margin: 10px 0; padding: 2px 0 2px 10px; border-left: 3px solid var(--f-border); color: var(--f-muted-fg); }
.fleet-preview-md a { color: var(--f-primary); text-decoration: underline; }
.fleet-preview-md hr { border: 0; border-top: 1px solid var(--f-border); margin: 12px 0; }
`

function ensureStyle(): void {
  // 已注入过就必须**覆盖内容**：面板重开不会重载页面，早退会让新版本的样式永远不生效。
  const existing = document.getElementById('dsh-fleet-style') as any
  if (existing !== null && existing !== undefined) {
    if (existing.textContent !== FLEET_CSS) existing.textContent = FLEET_CSS
    return
  }
  const style = document.createElement('style')
  style.id = 'dsh-fleet-style'
  style.textContent = FLEET_CSS
  document.head.appendChild(style)
}

function sessionState(session: SessionSummary): 'pending' | 'running' | 'idle' {
  if (session.pendingInteraction !== undefined && session.pendingInteraction !== null) return 'pending'
  if (session.running === true) return 'running'
  return 'idle'
}

function basename(path: string | undefined): string {
  if (path === undefined || path === '') return '(no cwd)'
  const parts = path.split(/[\\/]/)
  return parts[parts.length - 1] || path
}

function relativeTime(session: SessionSummary): string {
  const at = session.updatedAt
  if (typeof at !== 'number') return ''
  const seconds = Math.max(0, Math.round((Date.now() - at) / 1000))
  if (seconds < 60) return seconds + 's'
  if (seconds < 3600) return Math.round(seconds / 60) + 'm'
  return Math.round(seconds / 3600) + 'h'
}

/** Human label for the task table state machine. */
function taskStatusLabel(status: string): string {
  switch (status) {
    case 'queued': return '待派发'
    case 'dispatched': return '已派发'
    case 'running': return '执行中'
    case 'verifying': return '验收中'
    case 'rework': return '返工'
    case 'needs_decision': return '待拍板'
    case 'blocked': return '阻塞'
    case 'passed': return '已通过'
    case 'failed': return '失败'
    case 'paused': return '已暂停'
    default: return '未知'
  }
}

/** One session id in its comparable form: the host mixes `session-<uuid>` and bare `<uuid>` dirs. */
function sessionIdKey(id: string): string {
  return id.startsWith('session-') ? id.slice('session-'.length) : id
}

/** Session ids removed from the left column; unknown shapes are ignored.
 *
 * The state file is written by several generations of tools that used either
 * the `session-…` or the bare uuid spelling, and the old filter compared raw
 * strings, so a hidden id silently stopped matching (the "I hid it and it came
 * back" report). Store the canonical bare form and dedupe on it; the filter
 * normalizes both sides again. */
function normalizeHidden(raw: unknown): string[] {
  if (!Array.isArray(raw)) return []
  const out: string[] = []
  const seen = new Set<string>()
  for (const value of raw) {
    if (typeof value !== 'string' || value === '') continue
    const key = sessionIdKey(value)
    if (key === '' || seen.has(key)) continue
    seen.add(key)
    out.push(key)
    if (out.length >= 500) break
  }
  return out
}

/** Mirror of the host default; the server's own value arrives with /fleet/api/state. */
const DEFAULT_ARCHIVE_HOURS = 24

/** Hours since a task's last touch; undefined when the stamp is unusable. */
function taskAgeHours(task: FleetTask): number | undefined {
  const value = typeof task.updatedAt === 'string' ? task.updatedAt : ''
  if (value === '') return undefined
  const at = Date.parse(value)
  if (Number.isNaN(at)) return undefined
  return Math.max(0, (Date.now() - at) / 3600000)
}

/** Terminal states per the sidecar state machine (`fleetd report`). */
const TERMINAL_STATUSES = ['passed', 'failed', 'paused']

function isTerminalStatus(status: string): boolean {
  return TERMINAL_STATUSES.includes(status)
}

/**
 * Archived = explicit `archivedAt` (host timer or `fleetd archive`), OR the same
 * rule applied to old state that predates the field: a terminal card untouched
 * for `hours`. Old cards therefore fold away without a migration, and
 * 「显示归档」/`--restore` always bring them back — the card is never deleted
 * (contextmatrix's "archive is a view, not a delete").
 */
function isTaskArchived(task: FleetTask, hours = DEFAULT_ARCHIVE_HOURS): boolean {
  const stamp = typeof task.archivedAt === 'string' ? task.archivedAt : ''
  if (stamp !== '') return true
  if (!isTerminalStatus(task.status)) return false
  const age = taskAgeHours(task)
  return age !== undefined && age > Math.max(0, hours)
}

/** Stale window: gc flags it in state; the client only estimates as a fallback. */
const STALE_MINUTES = 30

function taskLastActivityMs(task: FleetTask): number | undefined {
  for (const value of [task.lastActivityAt, task.updatedAt, task.reportedAt]) {
    if (typeof value !== 'string' || value === '') continue
    const at = Date.parse(value)
    if (!Number.isNaN(at)) return at
  }
  return undefined
}

/** "刚刚"/"12m"/"3h"/"2d": one glance, no absolute clock. */
function relativeActivity(task: FleetTask, now = Date.now()): string {
  const at = taskLastActivityMs(task)
  if (at === undefined) return '未知'
  const minutes = Math.max(0, Math.round((now - at) / 60000))
  if (minutes < 1) return '刚刚'
  if (minutes < 60) return String(minutes) + 'm'
  if (minutes < 60 * 24) return String(Math.round(minutes / 60)) + 'h'
  return String(Math.round(minutes / (60 * 24))) + 'd'
}

/**
 * 「疑似卡住」: gc's durable `stale` mark, or — before a gc pass has run on old
 * state — a running/verifying card untouched for the same window. The fallback
 * is an estimate (the client cannot read session logs), so the card says so.
 */
function isTaskStale(task: FleetTask, staleMinutes = STALE_MINUTES, now = Date.now()): boolean {
  if (task.stale === true) return true
  if (isTaskArchived(task)) return false
  if (task.status !== 'running' && task.status !== 'verifying') return false
  const at = taskLastActivityMs(task)
  return at !== undefined && now - at > Math.max(0, staleMinutes) * 60000
}

/** Set true only when gc proved the worker is idle; the fallback sets nothing. */
function staleIsConfirmed(task: FleetTask): boolean {
  return task.stale === true
}

function hasNextAction(task: FleetTask): boolean {
  return typeof task.next_action === 'string' && task.next_action.trim() !== ''
}

function nextActionText(task: FleetTask): string | undefined {
  return hasNextAction(task) ? String(task.next_action).trim() : undefined
}

/** External objects in either stored shape (`{kind: value}` or `["kind=value"]`). */
function objectItems(task: FleetTask): string[] {
  const raw = task.objects
  const out: string[] = []
  if (Array.isArray(raw)) {
    for (const item of raw) {
      if (typeof item === 'string' && item.trim() !== '') out.push(item.trim())
    }
    return out
  }
  if (raw !== null && typeof raw === 'object') {
    for (const [kind, value] of Object.entries(raw as Record<string, unknown>)) {
      if (typeof value === 'string' && value.trim() !== '') out.push(kind + '=' + value.trim())
    }
  }
  return out
}

function hasExternalObjects(task: FleetTask): boolean {
  return objectItems(task).some((item) => /^(mr|branch|head|worker)=/.test(item))
}

/**
 * 「有无外部变化」: a recorded object moved since the card was written (gc stores
 * `objectsChangedAt`), then any card that carries an object, then cards that
 * still miss a next_action (someone must fill them), then freshest first.
 */
function taskSortKey(task: FleetTask): [number, number] {
  const priority = task.objectsChangedAt !== undefined && task.objectsChangedAt !== ''
    ? 0
    : hasExternalObjects(task)
      ? 1
      : hasNextAction(task) ? 3 : 2
  const at = taskLastActivityMs(task)
  return [priority, at === undefined ? 0 : -at]
}

function isToday(iso: string | undefined, now = new Date()): boolean {
  if (typeof iso !== 'string' || iso === '') return false
  const at = new Date(iso)
  if (Number.isNaN(at.getTime())) return false
  return at.getFullYear() === now.getFullYear()
    && at.getMonth() === now.getMonth()
    && at.getDate() === now.getDate()
}

type TaskGroupKey = 'running' | 'decision' | 'stale' | 'doneToday' | 'archived'

interface TaskGroup {
  key: TaskGroupKey
  label: string
  tasks: FleetTask[]
}

const TASK_GROUP_ORDER: Array<{ key: TaskGroupKey; label: string }> = [
  { key: 'running', label: '正在跑' },
  { key: 'decision', label: '待我决策' },
  { key: 'stale', label: '疑似卡住' },
  { key: 'doneToday', label: '已完成(今日)' },
  { key: 'archived', label: '归档' },
]

/** Statuses the operator must move personally: acceptance, decision, unfreeze. */
const DECISION_STATUSES = ['verifying', 'needs_decision', 'blocked', 'paused']
/** Statuses a worker is actively moving. */
const RUNNING_STATUSES = ['queued', 'dispatched', 'running', 'rework']

function taskGroupOf(task: FleetTask, options: TaskFilterOptions & { now?: Date } = {}): TaskGroupKey {
  const hours = options.archiveHours === undefined ? DEFAULT_ARCHIVE_HOURS : options.archiveHours
  if (isTaskArchived(task, hours)) return 'archived'
  if (isTaskStale(task, STALE_MINUTES, options.now === undefined ? Date.now() : options.now.getTime())) return 'stale'
  if (DECISION_STATUSES.includes(task.status)) return 'decision'
  if (RUNNING_STATUSES.includes(task.status)) return 'running'
  if (task.status === 'passed' || task.status === 'failed') {
    // `isTaskArchived` above already handled explicit archivedAt and the
    // archive-hours window. A terminal card that is still inside the window is
    // doneToday even if its updatedAt is yesterday; using isToday() here would
    // fold a 13h-old card into the collapsed archived group.
    return 'doneToday'
  }
  return 'decision'
}

/** Five groups in fixed order, each sorted by external movement then freshness. */
function groupTasks(tasks: FleetTask[], options: TaskFilterOptions & { now?: Date } = {}): TaskGroup[] {
  const buckets = new Map<TaskGroupKey, FleetTask[]>()
  for (const task of tasks) {
    const key = taskGroupOf(task, options)
    const bucket = buckets.get(key)
    if (bucket === undefined) buckets.set(key, [task])
    else bucket.push(task)
  }
  return TASK_GROUP_ORDER.map((entry) => {
    const bucket = buckets.get(entry.key) ?? []
    bucket.sort((left, right) => {
      const [lp, lt] = taskSortKey(left)
      const [rp, rt] = taskSortKey(right)
      return lp !== rp ? lp - rp : lt - rt
    })
    return { key: entry.key, label: entry.label, tasks: bucket }
  })
}

/** Who did the work: explicit field when valid, else derived from the bindings. */
function taskExecutor(
  task: FleetTask,
  commanderSessionId?: string,
): 'worker' | 'commander' | 'unassigned' {
  const explicit = task.executor
  if (explicit === 'worker' || explicit === 'commander' || explicit === 'unassigned') return explicit
  if (typeof task.workerSessionId === 'string' && task.workerSessionId !== '') return 'worker'
  const reporter = typeof task.reporterSessionId === 'string' ? task.reporterSessionId : ''
  if (reporter === '') return 'unassigned'
  // Old state / tests without a commander pointer: the reporter is the safest
  // guess for "the commander did it itself".
  if (commanderSessionId === undefined || commanderSessionId === '') return 'commander'
  return sessionIdKey(reporter) === sessionIdKey(commanderSessionId) ? 'commander' : 'unassigned'
}

const EXECUTOR_LABELS: Record<string, string> = {
  worker: 'worker 执行',
  commander: '主对话执行',
  unassigned: '未派发',
}

/** Valid exception classes only: `none` is an explicit value (rendered muted), absent is no badge. */
function taskException(task: FleetTask): 'readonly' | 'firefight' | 'none' | undefined {
  const value = task.exception
  if (value === 'readonly' || value === 'firefight' || value === 'none') return value
  return undefined
}

const EXCEPTION_LABELS: Record<string, string> = { readonly: '只读', firefight: '抢修', none: '无例外' }

interface EvidenceItem {
  path?: string
  recordedAt?: string
}

/** Normalize both stored evidence shapes; unknown members are ignored, not thrown on. */
function evidenceItems(raw: unknown): EvidenceItem[] {
  if (!Array.isArray(raw)) return []
  const out: EvidenceItem[] = []
  for (const item of raw) {
    if (typeof item === 'string') {
      if (item.trim() !== '') out.push({ path: item })
      continue
    }
    if (item === null || typeof item !== 'object' || Array.isArray(item)) continue
    const record = item as { path?: unknown; recordedAt?: unknown }
    const path = typeof record.path === 'string' && record.path.trim() !== '' ? record.path : undefined
    const recordedAt = typeof record.recordedAt === 'string' && record.recordedAt !== ''
      ? record.recordedAt
      : undefined
    if (path !== undefined || recordedAt !== undefined) out.push({ path, recordedAt })
  }
  return out
}

function evidenceCount(task: FleetTask): number {
  return evidenceItems(task.evidence).length
}

const NOTE_PREVIEW_CHARS = 72

/** One-line note preview + the full text for the tooltip; empty note means no row. */
function notePreview(task: FleetTask, max = NOTE_PREVIEW_CHARS): { text: string; full: string } | undefined {
  const full = typeof task.note === 'string' ? task.note.trim() : ''
  if (full === '') return undefined
  const oneLine = full.replace(/\s+/g, ' ')
  const chars = Array.from(oneLine)
  const text = chars.length > max ? chars.slice(0, max).join('') + '…' : oneLine
  return { text, full }
}

/** Short provenance badge; the raw value stays available through the tooltip. */
function sourceLabel(task: FleetTask): string | undefined {
  const source = typeof task.source === 'string' ? task.source.trim() : ''
  if (source === '') return undefined
  if (source === 'fleetd-report') return '命令上报'
  if (source === 'parse' || source === 'parser' || source === 'chat') return '对话汇报'
  return source.length > 16 ? source.slice(0, 16) + '…' : source
}

// ---------------------------------------------------------------------------
// File links inside the Fleet panel
//
// Why the host's sidebar preview cannot be used from here (2026-11-26 evidence,
// see docs/fleet-doc-preview-fix-20261126.md):
//   @deepseek-ai/dsh-client-ui-sidebar-right drives its on-screen Session with
//     show(layout.panelInfo.activePanelId === null ? selected?.sessionId : void 0)
//   so while a full main panel is open (Fleet registers one via slots.inject('main')),
//   the right sidebar has NO on-screen session and `sidebarRight.openResource()`
//   throws `sidebarRight: no session surface is mounted` (require(), L2922 of that
//   bundle). Without the Fleet plugin the same click happens in the conversation
//   view, where the surface exists — hence "plugin installed => broken".
//   b1224 called that API anyway, so it could never succeed.
//
// The supported substitute is the same authenticated route the built-in viewers
// use: GET /api/file?path=<absolute path> (dsh-api-session-controller). Fleet
// fetches it and renders its own preview drawer inside its panel; on any failure
// it shows a plain message and a "open via file route" link instead of the host
// raw error.
// ---------------------------------------------------------------------------

const LOCAL_FILE_EXT = /\.(?:md|markdown|txt|json|jsonl|ts|tsx|js|mjs|cjs|py|go|rs|css|html?|pdf|xlsx?|docx?|pptx?|png|jpe?g|gif|webp|svg|bmp|csv|log|ya?ml)$/i
const IMAGE_EXT = /\.(?:png|jpe?g|gif|webp|svg|bmp)$/i
const NO_INLINE_EXT = /\.(?:pdf|xlsx?|docx?|pptx?|zip|7z|rar|exe|dll|so|dylib|bin|mp[34]|wav|mov|avi|mkv)$/i

function isAbsolutePath(value: string): boolean {
  return value.startsWith('/') || /^[A-Za-z]:[\\/]/.test(value) || value.startsWith('\\\\')
}

function decodeFileUrl(href: string): string {
  try {
    const url = new URL(href)
    let path = decodeURIComponent(url.pathname)
    if (/^\/[A-Za-z]:\//.test(path)) path = path.slice(1)
    return path
  } catch {
    return ''
  }
}

/** Absolute `/`-separated path for a link, resolving relative ones against the session cwd. */
function absoluteLinkPath(rawPath: string, cwd: string | undefined): string {
  const normalized = rawPath.replace(/\\/g, '/')
  if (isAbsolutePath(normalized)) return normalized
  const root = (cwd ?? '').replace(/\\/g, '/').replace(/\/+$/, '')
  if (root === '') return normalized
  return root + '/' + normalized.replace(/^(?:\.\/)+/, '')
}

let activeSessions: SessionSummary[] = []
let activeSessionId: string | undefined

function sessionCwd(sessionId: string): string | undefined {
  const key = sessionIdKey(sessionId)
  const fromProps = activeSessions.find((session) => sessionIdKey(session.id) === key)
  if (fromProps?.cwd !== undefined && fromProps.cwd !== '') return fromProps.cwd
  return undefined
}

/** The host's authenticated file route URL for one absolute path ('' when unusable). */
function fileMediaUrl(path: string): string {
  if (!isAbsolutePath(path) || /^[/\\]{2}/.test(path) || /[\u0000-\u001f\u007f]/.test(path)) return ''
  const origin = typeof window !== 'undefined' && typeof window.location !== 'undefined' ? window.location : undefined
  const base = origin !== undefined && /^https?:/i.test(origin.origin) ? origin.origin + '/' : 'dsh-app://app/'
  try {
    return new URL('api/file?path=' + encodeURIComponent(path), base).href
  } catch {
    return ''
  }
}

/** Markdown gets rendered; other text files keep the raw <pre> view. */
const MARKDOWN_EXT = /\.(?:md|markdown)$/i

/** Escape the five HTML-significant characters before any presentational pass. */
function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

/** Only http(s), mailto and file-like paths become anchors in the preview. */
function safeHref(value: string): string {
  let url = value.trim()
  // External targets keep their section fragment.
  if (/^(?:https?:|mailto:)/i.test(url)) return url
  // A heading fragment on a local file link still targets the same document.
  const hash = url.indexOf('#')
  if (hash > 0 && looksLikeFilePath(url.slice(0, hash))) url = url.slice(0, hash)
  // Windows drive paths are absolute, not a scheme (`D:/x.md` must survive).
  if (/^[A-Za-z]:[\\/]/.test(url)) return url
  const scheme = url.match(/^([a-z][a-z0-9+.-]*):/i)
  if (scheme) {
    const proto = scheme[1].toLowerCase()
    if (proto === 'http' || proto === 'https' || proto === 'mailto') return url
    // Explicitly refuse javascript:/data:/vbscript:/file: even when the URL
    // basename ends in .md or another known file extension.
    return ''
  }
  if (isAbsolutePath(url) || looksLikeFilePath(url)) return url
  return ''
}

/** Relative link target resolved against the previewed file's directory. */
function previewHref(href: string, baseDir: string): string {
  if (baseDir === '' || /^[a-z][a-z0-9+.-]*:/i.test(href) || isAbsolutePath(href)) return href
  return joinFilePath(baseDir, href)
}

/** Inline markdown: code spans, links, bold, italic. Raw HTML stays escaped. */
function inlineMarkdown(text: string, baseDir = ''): string {
  const tokens: string[] = []
  const stash = (html: string): string => '\u0000t' + String(tokens.push(html) - 1) + '\u0000'

  // 1. Code spans are literal: stash them before links/emphasis can rewrite
  //    their content (`**x**` inside backticks must stay `**x**`).
  let out = text.replace(/`([^`]+)`/g, (_match: string, code: string) => stash('<code>' + escapeHtml(code) + '</code>'))

  // 2. Links: a destination may contain one level of balanced parentheses
  //    (for example https://en.wikipedia.org/wiki/Foo_(bar)).
  const renderLabel = (label: string): string => label
    .split(/(\u0000t\d+\u0000)/)
    .map((part) => {
      const token = /^\u0000t(\d+)\u0000$/.exec(part)
      return token === null ? escapeHtml(part) : (tokens[Number(token[1])] ?? '')
    })
    .join('')
  out = out.replace(/\[([^\]]+)\]\(((?:[^()\s]|\([^()]*\))+)\)/g, (match: string, label: string, href: string) => {
    const safe = safeHref(href)
    if (safe === '') return match
    const target = previewHref(safe, baseDir)
    return stash(
      '<a href="' + escapeHtml(target) + '" target="_blank" rel="noopener noreferrer">' + renderLabel(label) + '</a>',
    )
  })

  // 3. Escape the remaining text, apply emphasis, then restore stashed HTML so
  //    code spans and anchors are never re-parsed as Markdown.
  out = escapeHtml(out)
  out = out.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
  out = out.replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, '$1<em>$2</em>')
  return out.replace(/\u0000t(\d+)\u0000/g, (_match: string, index: string) => tokens[Number(index)] ?? '')
}

/**
 * Minimal dependency-free markdown renderer for the in-panel preview.
 * Supports headings, fenced code, lists, quotes, rules, links and emphasis.
 * Raw HTML is escaped first, so a local file cannot inject markup into the panel.
 */
function renderMarkdown(source: string, basePath = ''): string {
  const baseDir = basePath === '' ? '' : fileDirname(basePath)
  const inline = (value: string): string => inlineMarkdown(value, baseDir)
  const lines = String(source ?? '').replace(/\r\n?/g, '\n').split('\n')
  const out: string[] = []
  let paragraph: string[] = []
  let list: { tag: 'ul' | 'ol'; items: string[] } | null = null
  let quote: string[] = []
  let fence: { lang: string; body: string[] } | null = null

  const flushParagraph = (): void => {
    if (paragraph.length === 0) return
    out.push('<p>' + paragraph.map((line) => inline(line)).join('<br>') + '</p>')
    paragraph = []
  }
  const flushList = (): void => {
    if (list === null) return
    const items = list.items.map((item) => '<li>' + inline(item) + '</li>').join('')
    out.push('<' + list.tag + '>' + items + '</' + list.tag + '>')
    list = null
  }
  const flushQuote = (): void => {
    if (quote.length === 0) return
    out.push('<blockquote>' + quote.map((line) => inline(line)).join('<br>') + '</blockquote>')
    quote = []
  }
  const flushAll = (): void => { flushParagraph(); flushList(); flushQuote() }

  for (const line of lines) {
    if (fence !== null) {
      if (/^\s*```/.test(line)) {
        const cls = fence.lang === '' ? '' : ' class="language-' + escapeHtml(fence.lang) + '"'
        out.push('<pre><code' + cls + '>' + escapeHtml(fence.body.join('\n')) + '</code></pre>')
        fence = null
      } else {
        fence.body.push(line)
      }
      continue
    }
    const fenceStart = /^\s*```(\S*)\s*$/.exec(line)
    if (fenceStart !== null) {
      flushAll()
      fence = { lang: fenceStart[1] ?? '', body: [] }
      continue
    }
    if (/^\s*$/.test(line)) {
      flushAll()
      continue
    }
    const heading = /^(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line)
    if (heading !== null) {
      flushAll()
      const level = heading[1].length
      out.push('<h' + level + '>' + inline(heading[2]) + '</h' + level + '>')
      continue
    }
    if (/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
      flushAll()
      out.push('<hr>')
      continue
    }
    const quoted = /^\s*>\s?(.*)$/.exec(line)
    if (quoted !== null) {
      flushParagraph()
      flushList()
      quote.push(quoted[1])
      continue
    }
    const ordered = /^\s*\d+[.)]\s+(.*)$/.exec(line)
    if (ordered !== null) {
      flushParagraph()
      flushQuote()
      if (list === null || list.tag !== 'ol') {
        flushList()
        list = { tag: 'ol', items: [] }
      }
      list.items.push(ordered[1])
      continue
    }
    const bullet = /^\s*[-*+]\s+(.*)$/.exec(line)
    if (bullet !== null) {
      flushParagraph()
      flushQuote()
      if (list === null || list.tag !== 'ul') {
        flushList()
        list = { tag: 'ul', items: [] }
      }
      list.items.push(bullet[1])
      continue
    }
    flushList()
    flushQuote()
    paragraph.push(line)
  }
  if (fence !== null) out.push('<pre><code>' + escapeHtml(fence.body.join('\n')) + '</code></pre>')
  flushAll()
  return out.join('\n')
}

type FleetPreview = {
  kind: 'loading' | 'text' | 'markdown' | 'image' | 'message'
  path: string
  url: string
  text?: string
  message?: string
}

/** Click target for the current panel; set by FleetPanel, called by the capture handler. */
let previewOpener: ((path: string) => void) | undefined

const PREVIEW_MAX_CHARS = 400000

/** Invalidate late preview responses: closing or opening another file bumps the token. */
let previewRequestToken = 0

function closeFleetPreview(): void {
  previewRequestToken += 1
}

function openFleetPreview(path: string, show: (preview: FleetPreview) => void): void {
  const token = ++previewRequestToken
  const render = (preview: FleetPreview): void => {
    if (token === previewRequestToken) show(preview)
  }
  const url = fileMediaUrl(path)
  if (url === '') {
    render({ kind: 'message', path, url: '', message: '无法定位文件路径（不是绝对路径）。' })
    return
  }
  if (IMAGE_EXT.test(path)) {
    render({ kind: 'image', path, url })
    return
  }
  if (NO_INLINE_EXT.test(path)) {
    render({ kind: 'message', path, url, message: '该格式不支持内嵌预览，可用下面的文件链接在系统中打开。' })
    return
  }
  render({ kind: 'loading', path, url })
  fetch(url, { credentials: 'same-origin' })
    .then(async (response) => {
      if (!response.ok) throw new Error('HTTP ' + String(response.status))
      const body = await response.text()
      const text = body.length > PREVIEW_MAX_CHARS ? body.slice(0, PREVIEW_MAX_CHARS) + '\n…（已截断）' : body
      render({ kind: MARKDOWN_EXT.test(path) ? 'markdown' : 'text', path, url, text })
    })
    .catch((error: unknown) => {
      render({
        kind: 'message',
        path,
        url,
        message: '读取文件失败：' + (error instanceof Error ? error.message : String(error)),
      })
    })
}

/** Whether a raw value looks like a file path the panel can preview. */
function looksLikeFilePath(value: string): boolean {
  if (value === '' || value.length > 300 || /[\r\n]/.test(value)) return false
  if (isAbsolutePath(value)) return true
  // Dot-relative links name a file by definition (`../LICENSE`, `./Makefile`),
  // even when the last segment has no extension.
  if (/^\.{1,2}[\\/].+/.test(value)) return true
  const base = value.split('/').pop() ?? value
  // A bare sibling link (`change-flow.md`) is still a file link; the host
  // Markdown renderer uses that spelling for same-directory documents.
  return LOCAL_FILE_EXT.test(base)
}

/** `/repo/docs` + `../spec/x.md` -> `/repo/spec/x.md`; separators normalized to `/`. */
function joinFilePath(baseDir: string, relative: string): string {
  const base = baseDir.replace(/\\/g, '/').replace(/\/+$/, '')
  const segments = (base + '/' + relative.replace(/\\/g, '/')).split('/')
  const out: string[] = []
  for (const segment of segments) {
    if (segment === '') {
      if (out.length === 0) out.push('')
      continue
    }
    if (segment === '.') continue
    if (segment === '..') {
      if (out.length > 1 || (out.length === 1 && out[0] !== '')) out.pop()
      continue
    }
    out.push(segment)
  }
  return out.join('/')
}

/** Directory part of an absolute `/`-separated path ('' when there is none). */
function fileDirname(path: string): string {
  const normalized = path.replace(/\\/g, '/')
  const index = normalized.lastIndexOf('/')
  return index <= 0 ? '' : normalized.slice(0, index)
}

/** `@docs/a.md`, `@"docs/a b.md"`, `docs/a.md:12` -> `docs/a.md`. */
function decodeReferenceLabel(raw: string): string {
  let value = String(raw ?? '').trim()
  if (value === '' || value.length > 300 || /[\r\n]/.test(value)) return ''
  if (value.startsWith('@')) {
    value = value.slice(1).trim()
    if (value.startsWith('"') && value.endsWith('"') && value.length > 2) value = value.slice(1, -1)
    else value = value.replace(/[.,;:!?，。；：！？、）)]+$/u, '')
  }
  if (value === '' || !/^\.\.?[\\/]/.test(value)) {
    // Host-style line suffixes: `path:12`, `path:12:5`, `path#L12`, `path#L12-L20`.
    value = value.replace(/#L\d+(?:-L\d+)?$/i, '').replace(/:(\d+)(?::\d+|-(\d+))?$/, '')
  }
  // A heading fragment (`docs/a.md#workflow`) still names the same document.
  const hash = value.indexOf('#')
  if (hash > 0 && looksLikeFilePath(value.slice(0, hash))) value = value.slice(0, hash)
  return value
}

function clickSessionId(target: Element): string {
  const container = target.closest('[data-conversation-session]')
  return container?.getAttribute('data-conversation-session') || activeSessionId || ''
}

/** Resolve a raw click path against the session cwd; absolute paths need no session. */
function clickPath(raw: string, sessionId: string): string {
  if (raw === '') return ''
  if (isAbsolutePath(raw)) return absoluteLinkPath(raw, undefined)
  if (!looksLikeFilePath(raw)) return ''
  if (sessionId === '') return ''
  return absoluteLinkPath(raw, sessionCwd(sessionId))
}

/** Raw path carried by a file chip / path-looking element, or ''. */
function rawPathFromElement(element: Element, options: { allowText?: boolean; tokenOnly?: boolean } = {}): string {
  // File-reference chips render only a short label; the raw reference lives in
  // `title` (e.g. `@state/report.md`), so read it before the visible text.
  const title = decodeReferenceLabel(element.getAttribute('title') ?? '')
  if (looksLikeFilePath(title)) return title
  if (options.allowText === false) return ''
  const text = decodeReferenceLabel(element.textContent ?? '')
  // A composite container (task card, list row) concatenates its children's
  // text; only a single-token label can safely be read as a file name.
  if (options.tokenOnly === true && /\s/.test(text)) return ''
  if (looksLikeFilePath(text)) return text
  return ''
}

/** Absolute path for a click inside a code chip / path-looking button, or ''. */
function elementFilePath(element: Element, sessionId: string, options: { allowText?: boolean; tokenOnly?: boolean } = {}): string {
  return clickPath(rawPathFromElement(element, options), sessionId)
}

function anchorFilePath(anchor: Element, sessionId: string): string {
  const href = (anchor.getAttribute('href') ?? '').trim()
  if (href === '' || href.startsWith('#') || /^(?:https?|mailto|tel|data|blob|javascript|dsh-app):/i.test(href)) return ''
  let raw = href.startsWith('file:') ? decodeFileUrl(href) : href
  if (/%[0-9a-f]{2}/i.test(raw)) {
    try { raw = decodeURIComponent(raw) } catch { /* keep the encoded spelling */ }
  }
  if (raw === '') return ''
  return clickPath(decodeReferenceLabel(raw), sessionId)
}

/** Resolve the file path a click in the Fleet panel points at, or ''. */
function clickFilePath(target: Element): string {
  if (target.closest('[data-fleet-panel="root"]') === null) return ''
  const sessionId = clickSessionId(target)
  const anchor = target.closest('a[href]')
  if (anchor !== null) {
    const path = anchorFilePath(anchor, sessionId)
    if (path !== '') return path
  }
  const code = target.closest('code')
  if (code !== null && code.parentElement?.closest('pre') === null) {
    if (typeof window !== 'undefined' && typeof window.getSelection === 'function') {
      const selection = window.getSelection()
      if (selection !== null && selection.isCollapsed === false) return ''
    }
    const path = elementFilePath(code, sessionId)
    if (path !== '') return path
  }
  const interactive = target.closest('button, [role="button"], [role="link"]')
  if (interactive !== null) {
    // Only a real <button> may be identified by its label; a composite
    // role=button container (task card, list row) is a UI target, not a file
    // reference, and must keep its own click handler.
    const tag = String((interactive as unknown as { tagName?: string }).tagName ?? '').toLowerCase()
    return elementFilePath(interactive, sessionId, { allowText: tag === 'button', tokenOnly: true })
  }
  return ''
}

/**
 * Read an optional host service without the inject contract.
 *
 * Cordis' context proxy throws `cannot get property "<name>" without inject` for
 * EVERY service the plugin did not declare in `inject`, so a direct read must
 * always sit inside its own try/catch — a guard placed after the read is no guard
 * at all. `ctx.get()` is the inject-free lookup and is tried first; the declared
 * property face stays as a fallback for hosts whose `get` is unavailable. A
 * service this host does not provide resolves to undefined, never to a throw.
 */
function optionalService<T extends object>(ctx: ClientContext | undefined, name: string): T | undefined {
  if (ctx === undefined) return undefined
  try {
    const looked = ctx.get?.(name)
    if (looked !== null && typeof looked === 'object') return looked as T
  } catch {
    /* the service is optional; fall through to the declared-property face */
  }
  let direct: unknown
  try { direct = (ctx as unknown as Record<string, unknown>)[name] } catch { direct = undefined }
  return direct !== null && typeof direct === 'object' ? (direct as T) : undefined
}

/** Host service face; Fleet does not inject it, so read it lazily and optionally. */
function sidebarRightService(ctx: ClientContext | undefined): SidebarRightService | undefined {
  return optionalService<SidebarRightService>(ctx, 'sidebarRight')
}

/**
 * Whether the host right sidebar currently owns a mounted surface for this
 * session. Fleet is a main panel, so the host clears its on-screen session and
 * this is normally false; on any layout where a surface does exist the click is
 * left entirely to the host (native preview, no behavior change).
 */
function hasSidebarSurface(sidebarRight: SidebarRightService | undefined, sessionId: string): boolean {
  if (sidebarRight === undefined) return false
  try {
    if (typeof sidebarRight.screen === 'function') {
      const screen = sidebarRight.screen()
      if (screen === null || screen === undefined || screen.surface === undefined) return false
      const mounted = typeof screen.sessionId === 'string' ? sessionIdKey(screen.sessionId) : ''
      if (sessionId === '' || mounted === '') return false
      return mounted === sessionIdKey(sessionId)
    }
  } catch {
    return false
  }
  // A host face that cannot name its on-screen session cannot prove the surface
  // belongs to the clicked one; the safe answer is "no usable surface".
  return false
}

/**
 * Resolve one click: true when the fallback owns it (and the caller must stop
 * the host handler), false when the host surface will serve it or it is not a
 * file click at all. The optional host lookup runs only after the target is
 * known to be a file link, so unrelated clicks never touch the service.
 */
function fileLinkClick(
  target: Element,
  options: {
    sidebarRight?: SidebarRightService
    readSidebarRight?: () => SidebarRightService | undefined
    openPreview?: (path: string) => void
  } = {},
): boolean {
  const path = clickFilePath(target)
  if (path === '') return false
  const sidebarRight = options.readSidebarRight === undefined ? options.sidebarRight : options.readSidebarRight()
  if (hasSidebarSurface(sidebarRight, clickSessionId(target))) return false
  if (options.openPreview !== undefined) options.openPreview(path)
  return true
}

/** Capture clicks on links / inline-code paths / file chips inside the Fleet panel. */
function installFileLinkFallback(
  readSidebarRight: () => SidebarRightService | undefined,
  readPreviewOpener: () => ((path: string) => void) | undefined = () => previewOpener,
): () => void {
  if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') {
    return () => {}
  }
  const handler = (event: Event): void => {
    const target = event.target as Element | null
    if (target === null || typeof target.closest !== 'function') return
    const openPreview = readPreviewOpener()
    if (openPreview === undefined) return
    // Window capture runs before the host's document/React listeners, so the
    // host never reaches `sidebarRight` (and never shows its raw error) first.
    if (!fileLinkClick(target, { readSidebarRight, openPreview })) return
    event.preventDefault()
    event.stopPropagation()
  }
  window.addEventListener('click', handler, true)
  return () => window.removeEventListener('click', handler, true)
}

/** Validate tasks read from /fleet/api/state (never trust the wire). */
function normalizeTasks(raw: unknown): FleetTask[] {
  if (!Array.isArray(raw)) return []
  const tasks: FleetTask[] = []
  for (const item of raw) {
    if (item === null || typeof item !== 'object') continue
    const record = item as Record<string, unknown>
    if (typeof record.id !== 'string' || record.id === '') continue
    if (typeof record.title !== 'string') continue
    if (typeof record.status !== 'string') continue
    const acceptance = record.acceptance as { passed?: unknown; failed?: unknown } | null | undefined
    // Keep unknown fields verbatim (source/reportedAt/note/evidence, future
    // ones); only the fields the UI owns are normalized.
    const task = {
      ...record,
      id: record.id,
      title: record.title,
      workspace: typeof record.workspace === 'string' ? record.workspace : '',
      workerSessionId: typeof record.workerSessionId === 'string' ? record.workerSessionId : '',
      reporterSessionId: typeof record.reporterSessionId === 'string' ? record.reporterSessionId : undefined,
      status: record.status,
      round: typeof record.round === 'number' ? record.round : 1,
      updatedAt: typeof record.updatedAt === 'string' ? record.updatedAt : '',
      acceptance: acceptance !== undefined && acceptance !== null
        && typeof acceptance.passed === 'number' && typeof acceptance.failed === 'number'
        ? { passed: acceptance.passed, failed: acceptance.failed }
        : undefined,
    } as FleetTask
    if (task.reporterSessionId === undefined) delete task.reporterSessionId
    if (task.acceptance === undefined) delete task.acceptance
    tasks.push(task)
  }
  return tasks
}

/** Tolerant reader for the host's pending-summary list (banner only). */
function normalizePending(raw: unknown): PendingItem[] {
  if (!Array.isArray(raw)) return []
  const items: PendingItem[] = []
  for (const value of raw) {
    if (value === null || typeof value !== 'object') continue
    const record = value as Record<string, unknown>
    if (typeof record.key !== 'string' || record.key === '') continue
    items.push({
      key: record.key,
      kind: typeof record.kind === 'string' ? record.kind : 'turn-end',
      taskId: typeof record.taskId === 'string' ? record.taskId : '',
      round: typeof record.round === 'number' ? record.round : 0,
      reason: typeof record.reason === 'string' ? record.reason : '',
      title: typeof record.title === 'string' ? record.title : undefined,
      status: typeof record.status === 'string' ? record.status : undefined,
      sessionId: typeof record.sessionId === 'string' ? record.sessionId : undefined,
      ageMinutes: typeof record.ageMinutes === 'number' ? record.ageMinutes : undefined,
      updatedAt: typeof record.updatedAt === 'string' ? record.updatedAt : undefined,
      at: typeof record.at === 'string' ? record.at : undefined,
    })
  }
  return items.slice(0, 50)
}

/** One human line for the pinned banner; unknown kinds stay informative. */
function pendingLabel(item: PendingItem): string {
  const who = item.taskId !== '' ? item.taskId : (item.sessionId ?? '会话')
  const status = item.status !== undefined && item.status !== '' ? ' ' + taskStatusLabel(item.status) : ''
  const age = item.ageMinutes !== undefined ? ' ' + String(Math.round(item.ageMinutes)) + 'm' : ''
  const reason = item.reason !== '' ? ' · ' + item.reason : ''
  return who + status + age + reason
}

/**
 * Keyboard activation for the card's own role=button handler. Nested controls
 * (the 「主」 pin button) must not activate the card: their keydown bubbles up
 * after the button handles it, so only the card itself may trigger selection.
 */
function isActivationKey(event: { key?: string; target?: unknown; currentTarget?: unknown }): boolean {
  if (event.key !== 'Enter' && event.key !== ' ') return false
  return event.target === event.currentTarget
}

/**
 * True only once the session snapshot has content and still lacks the id:
 * an empty snapshot means "still loading", not "deleted".
 */
function isSessionMissing(id: string | undefined, sessionIds: string[]): boolean {
  if (id === undefined || id === '' || sessionIds.length === 0) return false
  const key = sessionIdKey(id)
  return !sessionIds.some((candidate) => sessionIdKey(candidate) === key)
}

/** What a task-card click opens, and the parent address a subagent retain needs. */
interface TaskOpenPlan {
  sessionId: string
  parentId: string | undefined
  via: 'worker' | 'reporter'
}

/**
 * Which session a task card opens.
 *
 * A worker binding still wins: when the panel's snapshot lists that session, the
 * id is taken from the snapshot so `session-<uuid>` / bare `<uuid>` spellings both
 * reach `sessions.retain` in the form the host knows; an unlisted worker may be a
 * subagent the list does not carry, so its raw id is passed through for the host
 * to resolve through `subagentAddress`. Without a worker binding the card falls
 * back to the reporting session, but only when that session is really in the
 * snapshot: `sessions.retain()` throws `unknown session` for an id it does not
 * know, so an unlisted id must never reach `select()`.
 */
function planTaskOpen(
  task: { workerSessionId?: string; reporterSessionId?: string },
  sessions: Array<{ id: string }>,
): TaskOpenPlan | undefined {
  const worker = typeof task.workerSessionId === 'string' ? task.workerSessionId : ''
  const reporter = typeof task.reporterSessionId === 'string' ? task.reporterSessionId : ''
  const listed = (id: string): string | undefined => {
    if (id === '') return undefined
    const hit = sessions.find((session) => sessionIdKey(session.id) === sessionIdKey(id))
    return hit === undefined ? undefined : hit.id
  }
  // The parent address follows the same rule: the snapshot spelling when known.
  const reporterId = listed(reporter) ?? (reporter === '' ? undefined : reporter)
  if (worker !== '') {
    return { sessionId: listed(worker) ?? worker, parentId: reporterId, via: 'worker' }
  }
  const listedReporter = listed(reporter)
  if (listedReporter === undefined) return undefined
  // A reporter is a parent, never its own parent.
  return { sessionId: listedReporter, parentId: undefined, via: 'reporter' }
}

/**
 * Render a subtree, turning a thrown render into one visible line.
 *
 * React unmounts the whole panel when a component throws during render, taking
 * the composer with it; containing the throw keeps the panel (and the host's
 * input box) alive no matter what an embedded slot does.
 */
function containRender(label: string, render: () => unknown): unknown {
  try {
    return render()
  } catch (error) {
    console.error('[dsh-fleet] ' + label + ':', error)
    return h('div', { className: 'fleet-warn' }, label + '：' + (error instanceof Error ? error.message : String(error)))
  }
}

/**
 * The center pane must be the SAME conversation the briefing goes into. The host
 * does not hand the main panel a current-session id, so we bind it ourselves via
 * `sessions.retain(commanderId)` + `SessionProvider`: visible == injection target
 * by construction, not by whichever session the host happens to show.
 */
function shouldBindCenter(
  commanderId: string | undefined,
  hasSessionProvider: boolean,
  canRetain: boolean,
): boolean {
  return commanderId !== undefined && commanderId !== '' && hasSessionProvider && canRetain
}

interface InjectionSlot {
  targetId?: string
  state: string
  message: string
}

interface InjectionView {
  state: string
  label: string
  title: string
  message: string
}

/**
 * Injection state is per target: switching the commander must not keep showing
 * 「已注入」 for a session that never received the briefing (and must not force a
 * no-op re-injection either).
 */
function resolveInjectionView(
  slot: InjectionSlot,
  commanderId: string | undefined,
  alreadyInjected: boolean,
): InjectionView {
  const active = commanderId !== undefined && slot.targetId === commanderId
  const state = active ? slot.state : 'idle'
  const showOk = state === 'ok' || (state === 'idle' && alreadyInjected)
  return {
    state: showOk ? 'ok' : state,
    label: state === 'sending' ? '注入中…' : showOk ? '已注入 ✓' : '启动指挥台',
    title: showOk
      ? '同版本已注入；再次点击会强制重新注入'
      : '把总监工简报注入主对话（不唤醒模型）',
    message: active ? slot.message : '',
  }
}

/**
 * Retain a session for inline rendering. Ordinary sessions retain by id; subagent
 * sessions (Agent Teams workers) need their durable direct-parent address, which
 * the host resolves through `subagentAddress` (refresh the parent catalog first).
 */
async function retainWorkerSession(id: string, parentId: string | undefined): Promise<SessionReference | undefined> {
  const ctx = ctxRef.current
  if (ctx === undefined || typeof ctx.sessions.retain !== 'function') return undefined
  const direct = tryRetain(ctx, id)
  if (direct !== undefined) return direct
  if (parentId !== undefined && typeof ctx.sessions.refreshSubagents === 'function') {
    try { await ctx.sessions.refreshSubagents(parentId) } catch { /* catalog refresh is best effort */ }
  }
  // Subagent address is a durable direct-parent address; the host validates it on
  // history open. Build it from the report's reporter (the parent) when the client
  // catalog has not discovered the child yet.
  const address = ctx.sessions.subagentAddress?.(id)
    ?? (parentId === undefined ? undefined : { parentSessionId: parentId, childSessionId: id, mode: 'continuable' as const })
  if (address === undefined) return undefined
  return tryRetain(ctx, address)
}

function tryRetain(ctx: ClientContext, target: string | SubagentAddress): SessionReference | undefined {
  try {
    return ctx.sessions.retain?.(target, { source: 'fleet-detail' })
  } catch {
    return undefined
  }
}

/** Fallback: open the worker in the host's own native view (subagent aware). */
async function openWorkerNative(id: string, parentId: string | undefined): Promise<void> {
  const ctx = ctxRef.current
  if (ctx === undefined) return
  if (parentId !== undefined && typeof ctx.sessions.refreshSubagents === 'function') {
    try { await ctx.sessions.refreshSubagents(parentId) } catch { /* best effort */ }
  }
  const address = ctx.sessions.subagentAddress?.(id)
    ?? (parentId === undefined ? undefined : { parentSessionId: parentId, childSessionId: id, mode: 'continuable' as const })
  try {
    if (address !== undefined && typeof ctx.sessions.openSubagent === 'function') {
      ctx.sessions.openSubagent(address)
      return
    }
    ctx.sessions.open?.(id)
  } catch (error) {
    console.warn('[dsh-fleet] native worker open failed:', error)
  }
}

/** Open a session natively; optionally re-enter the panel after the switch. */
function focusSession(id: string, options: { select?: boolean; reenter?: boolean } = {}): void {
  const ctx = ctxRef.current
  if (ctx === undefined) return
  if (options.select !== false) {
    try { window.localStorage.setItem(SELECTED_KEY, id) } catch { /* private mode */ }
  }
  // `uiWorkspace` is not in `inject` either: read it through the guarded face so a
  // host composition without that service cannot throw out of this handler.
  const workspace = optionalService<UiWorkspaceService>(ctx, 'uiWorkspace')
  try {
    if (workspace?.openSession !== undefined) workspace.openSession(id)
    else ctx.sessions.open?.(id)
  } catch (error) {
    console.warn('[dsh-fleet] openSession failed:', error)
  }
  if (options.reenter === false) return
  // The center pane now binds its own commander session, but re-entering keeps
  // the host's current session (sidebar, native page) in sync with the switch.
  window.setTimeout(() => {
    try { ctx.layout.selectPanel?.(PANEL_KEY) } catch (error) { console.warn('[dsh-fleet] selectPanel failed:', error) }
  }, 30)
}

function SessionCard(props: { session: SessionSummary; selected: boolean; onSelect: (id: string) => void; onPin: (id: string) => void; onRemove: (id: string) => void }): unknown {
  const session = props.session
  const state = sessionState(session)
  const title = session.displayTitle !== undefined && session.displayTitle !== '' ? session.displayTitle : session.id.slice(0, 12)
  const badges: unknown[] = []
  if (state === 'pending') badges.push(h('span', { key: 'b', className: 'fleet-badge', 'data-kind': 'pending' }, '待确认'))
  else if (state === 'running') badges.push(h('span', { key: 'b', className: 'fleet-badge', 'data-kind': 'running' }, '运行中'))
  return h('div', {
    role: 'button',
    tabIndex: 0,
    className: 'fleet-card',
    'data-selected': props.selected ? 'true' : 'false',
    'data-session-id': session.id,
    title: session.id + '\n' + (session.cwd ?? ''),
    onClick: () => { props.onSelect(session.id) },
    onKeyDown: (event: any) => {
      if (!isActivationKey(event)) return
      event.preventDefault?.()
      props.onSelect(session.id)
    },
  }, [
    h('div', { key: 'top', className: 'fleet-card-top' }, [
      h('span', { key: 'dot', className: 'fleet-dot', 'data-state': state }),
      h('span', { key: 'title', className: 'fleet-title' }, title),
      h('span', { key: 'time', className: 'fleet-time' }, relativeTime(session)),
      h('button', {
        key: 'pin',
        type: 'button',
        className: 'fleet-pin',
        title: '设为主对话：打开该会话并注入总监工简报',
        'aria-label': '设为主对话',
        // The card is role=button; stop both click and keydown so pinning never
        // also expands the worker pane (mouse and keyboard behave the same).
        onClick: (event: any) => { event.stopPropagation(); props.onPin(session.id) },
        onKeyDown: (event: any) => { event.stopPropagation() },
      }, '主'),
      h('button', {
        key: 'remove',
        type: 'button',
        className: 'fleet-remove',
        title: '从侧栏移除（只隐藏卡片，会话本体和正在跑的 agent 都不受影响；底部可一键恢复）',
        'aria-label': '从侧栏移除该会话',
        onClick: (event: any) => { event.stopPropagation(); props.onRemove(session.id) },
        onKeyDown: (event: any) => { event.stopPropagation() },
      }, '\u00D7'),
    ]),
    h('div', { key: 'meta', className: 'fleet-meta' }, [
      h('span', { key: 'cwd' }, basename(session.cwd)),
      ...badges,
    ]),
  ])
}

function SessionGroups(props: { sessions: SessionSummary[]; selected?: string; filter: string; onSelect: (id: string) => void; onPin: (id: string) => void; onRemove: (id: string) => void }): unknown {
  const filtered = props.sessions.filter((session) => {
    if (props.filter === 'running') return sessionState(session) === 'running'
    if (props.filter === 'pending') return sessionState(session) === 'pending'
    return true
  })
  const groups = new Map<string, SessionSummary[]>()
  for (const session of filtered) {
    const key = session.cwd ?? '(no cwd)'
    const bucket = groups.get(key)
    if (bucket === undefined) groups.set(key, [session])
    else bucket.push(session)
  }
  const rows: unknown[] = []
  for (const entry of groups) {
    rows.push(h('div', { key: 'g:' + entry[0] }, [
      h('div', { key: 't', className: 'fleet-group-title' }, [
        h('span', { key: 'icon' }, '\u25B8'),
        h('span', { key: 'p', className: 'path', title: entry[0] }, entry[0]),
        h('span', { key: 'n', className: 'n' }, String(entry[1].length)),
      ]),
      ...entry[1].map((session) => h(SessionCard, {
        key: session.id,
        session,
        selected: sessionIdKey(session.id) === (props.selected === undefined ? '' : sessionIdKey(props.selected)),
        onSelect: props.onSelect,
        onPin: props.onPin,
        onRemove: props.onRemove,
      })),
    ]))
  }
  if (rows.length === 0) rows.push(h('div', { key: 'empty', className: 'fleet-empty' }, '没有匹配的会话。'))
  return h('div', null, rows)
}

/** Left-column filter for parsed tasks (status buckets, not raw strings).
 *
 * `all` is the working view: archived cards (explicit `archivedAt`, or terminal
 * cards older than `archiveHours` — the same rule the host timer persists) are
 * folded away. `showArchived` re-includes them in every bucket; the card and its
 * evidence stay in state, so this is a view rule, not a data deletion. */
interface TaskFilterOptions {
  showArchived?: boolean
  archiveHours?: number
}

function filterTasks(tasks: FleetTask[], filter: string, options: TaskFilterOptions = {}): FleetTask[] {
  const showArchived = options.showArchived === true
  const hours = typeof options.archiveHours === 'number'
    && Number.isFinite(options.archiveHours) && options.archiveHours >= 0
    ? options.archiveHours
    : DEFAULT_ARCHIVE_HOURS
  const base = showArchived ? tasks : tasks.filter((task) => !isTaskArchived(task, hours))
  if (filter === 'active') {
    return base.filter((task) => ['queued', 'dispatched', 'running', 'verifying', 'rework', 'blocked', 'paused'].includes(task.status))
  }
  if (filter === 'decision') return base.filter((task) => task.status === 'needs_decision')
  if (filter === 'done') return base.filter((task) => task.status === 'passed' || task.status === 'failed')
  return base
}

/** Task table parsed by the host from fixed-format reports. */
function TaskList(props: {
  tasks: FleetTask[]
  sessions: SessionSummary[]
  filter?: string
  archiveHours?: number
  commanderSessionId?: string
  /** All cards, before the archive/visibility filter: explains an empty list. */
  total?: number
  /** Archived group expanded? Controlled by the left column's 「归档」 toggle. */
  showArchived?: boolean
  onToggleArchived?: () => void
  /** `false` renders one flat list (used by tests/older embedding). */
  grouped?: boolean
  /** Injectable clock for deterministic group tests. */
  now?: Date
  onOpen: (task: FleetTask) => void
  onRemove: (id: string) => void
}): unknown {
  if (props.tasks.length === 0) {
    if (typeof props.total === 'number' && props.total > 0) {
      return h('div', { className: 'fleet-empty' },
        '当前筛选下没有卡片；全部 ' + String(props.total) + ' 张可能已归档，点「显示归档」查看（数据仍在）。')
    }
    return h('div', { className: 'fleet-empty' },
      props.filter !== undefined && props.filter !== 'all'
        ? '没有匹配的任务。'
        : '还没有任务。主对话按「**汇报 · T01 …**」格式输出汇报后，任务会自动出现在这里。')
  }
  const hours = typeof props.archiveHours === 'number' ? props.archiveHours : DEFAULT_ARCHIVE_HOURS
  const now = props.now ?? new Date()

  const renderCard = (task: FleetTask): unknown => {
    const worker = task.workerSessionId === ''
      ? undefined
      : props.sessions.find((candidate) => sessionIdKey(candidate.id) === sessionIdKey(task.workerSessionId))
    const reporter = task.reporterSessionId === undefined
      ? undefined
      : props.sessions.find((candidate) => sessionIdKey(candidate.id) === sessionIdKey(task.reporterSessionId))
    const labelOf = (session: SessionSummary | undefined): string => session === undefined
      ? ''
      : (session.displayTitle !== undefined && session.displayTitle !== '' ? session.displayTitle : session.id.slice(0, 8))
    const sessionLabel = worker !== undefined
      ? labelOf(worker)
      : task.workerSessionId !== ''
        // Host may retain subagent sessions that the sidebar list does not show.
        ? task.workerSessionId.slice(0, 8) + '（未列出）'
        : reporter !== undefined
          ? '汇报：' + labelOf(reporter)
          : '未绑定 worker'
    const archived = isTaskArchived(task, hours)
    const executor = taskExecutor(task, props.commanderSessionId)
    const exception = taskException(task)
    const evidence = evidenceItems(task.evidence)
    const note = notePreview(task)
    const source = sourceLabel(task)
    const nextAction = nextActionText(task)
    const objects = objectItems(task)
    const meta: unknown[] = [h('span', { key: 'r' }, '第 ' + String(task.round) + ' 轮')]
    if (task.acceptance !== undefined) {
      meta.push(h('span', { key: 'a' }, '✅' + String(task.acceptance.passed) + ' ❌' + String(task.acceptance.failed)))
    }
    meta.push(h('span', { key: 'la', title: taskLastActivityMs(task) === undefined
      ? '没有可用的时间戳'
      : '最后活动 ' + new Date(taskLastActivityMs(task) ?? now.getTime()).toISOString() },
    '最后 ' + relativeActivity(task, now.getTime())))
    meta.push(h('span', {
      key: 's',
      title: task.workerSessionId === ''
        ? reporter !== undefined
          ? '未绑定 worker 会话；点击打开汇报人会话'
          : task.reporterSessionId !== undefined && task.reporterSessionId !== ''
            ? '未绑定 worker 会话；汇报人会话未在列表里，点击不跳转'
            : '汇报未包含 worker 会话；点击不跳转'
        : task.workerSessionId,
    }, sessionLabel))
    meta.push(h('span', {
      key: 'e',
      className: 'fleet-badge',
      'data-kind': 'executor',
      'data-executor': executor,
      title: executor === 'worker'
        ? 'worker 会话：' + task.workerSessionId
        : executor === 'commander'
          ? '主对话自己执行/汇报（无独立 worker 绑定）'
          : '没有 worker 绑定，也不是主对话自己汇报',
    }, EXECUTOR_LABELS[executor]))
    if (typeof task.owner === 'string' && task.owner !== '') {
      meta.push(h('span', {
        key: 'own',
        className: 'fleet-badge',
        'data-kind': 'owner',
        title: '负责人（下一步该谁动）：' + task.owner,
      }, '负责人 ' + task.owner))
    }
    if (objects.length > 0) {
      meta.push(h('span', {
        key: 'obj',
        className: 'fleet-badge',
        'data-kind': 'objects',
        title: objects.join('\n'),
      }, '外部对象 ' + String(objects.length)))
    }
    if (exception !== undefined) {
      meta.push(h('span', {
        key: 'x',
        className: 'fleet-badge',
        'data-kind': 'exception',
        'data-value': exception,
        title: exception === 'readonly'
          ? '只读例外：允许跳过写入类验收'
          : exception === 'firefight'
            ? '抢修例外：允许缩短验收流程'
            : '本次明确声明无例外',
      }, EXCEPTION_LABELS[exception]))
    }
    if (evidence.length > 0) {
      const evidenceTitle = evidence
        .map((item) => item.path ?? (item.recordedAt === undefined ? '' : '记录于 ' + item.recordedAt))
        .filter((line) => line !== '')
        .slice(0, 5)
        .join('\n')
      meta.push(h('span', {
        key: 'ev',
        className: 'fleet-badge',
        'data-kind': 'evidence',
        title: evidenceTitle === '' ? '共 ' + String(evidence.length) + ' 条证据' : evidenceTitle,
      }, '证据 ' + String(evidence.length)))
    }
    if (source !== undefined) {
      meta.push(h('span', {
        key: 'src',
        className: 'fleet-badge',
        'data-kind': 'source',
        title: 'source=' + String(task.source),
      }, source))
    }
    const archivedTitle = typeof task.archivedAt === 'string' && task.archivedAt !== ''
      ? '归档于 ' + task.archivedAt + '（卡片仍在，可点开查看详情）'
      : '终态超过 ' + String(hours) + 'h，已折叠（卡片仍在，可点开查看详情）'
    const stale = isTaskStale(task, STALE_MINUTES, now.getTime())
    return h('div', {
      key: task.id,
      role: 'button',
      tabIndex: 0,
      className: 'fleet-task',
      'data-task-id': task.id,
      'data-status': task.status,
      'data-archived': archived ? 'true' : 'false',
      'data-stale': stale ? 'true' : 'false',
      'data-executor': executor,
      title: task.title + (task.workspace === '' ? '' : '\n' + task.workspace)
        + (nextAction === undefined ? '\n缺 next_action（待补充下一步）' : '\n下一步：' + nextAction)
        + (task.workerSessionId === '' ? '\n未绑定 worker 会话（汇报里没有「会话」字段）' : ''),
      onClick: () => props.onOpen(task),
      onKeyDown: (event: any) => {
        if (!isActivationKey(event)) return
        event.preventDefault?.()
        props.onOpen(task)
      },
    }, [
      h('span', { key: 'top', className: 'fleet-task-top' }, [
        h('span', { key: 'id', className: 'fleet-task-id' }, task.id),
        h('span', { key: 't', className: 'fleet-task-title' }, task.title),
        stale
          ? h('span', {
            key: 'st',
            className: 'fleet-badge',
            'data-kind': 'stale',
            title: staleIsConfirmed(task)
              ? 'gc 已确认：worker 无活动、外部对象无变化（' + relativeActivity(task, now.getTime()) + ' 未动）'
              : '客户端估算：running/verifying 超过 ' + String(STALE_MINUTES) + 'm 未动（等 gc 确认）',
          }, '疑似卡住')
          : null,
        archived
          ? h('span', {
            key: 'arch',
            className: 'fleet-badge',
            'data-kind': 'archived',
            title: archivedTitle,
          }, '已归档')
          : null,
        h('span', { key: 'b', className: 'fleet-badge', 'data-kind': task.status }, taskStatusLabel(task.status)),
        h('button', {
          key: 'x',
          type: 'button',
          className: 'fleet-task-x',
          title: '从任务列表删除（只删这张卡，不动会话）',
          'aria-label': '从任务列表删除',
          onClick: (event: any) => { event.stopPropagation(); props.onRemove(task.id) },
          onKeyDown: (event: any) => { event.stopPropagation() },
        }, '\u00D7'),
      ]),
      h('span', { key: 'meta', className: 'fleet-task-meta' }, meta),
      nextAction === undefined
        ? h('span', {
          key: 'na-missing',
          className: 'fleet-task-next',
          'data-missing': 'true',
          title: '这张卡没有 next_action：用 `fleetd report --task ' + task.id + ' --next-action "…"` 补一句',
        }, '待补充下一步')
        : h('span', {
          key: 'na',
          className: 'fleet-task-next',
          title: '下一步：' + nextAction,
        }, '→ ' + nextAction),
      note === undefined
        ? null
        : h('span', {
          key: 'note',
          className: 'fleet-task-note',
          title: note.full,
        }, note.text),
    ])
  }

  if (props.grouped === false) {
    return h('div', null, props.tasks.map(renderCard))
  }
  const groups = groupTasks(props.tasks, { archiveHours: hours, now })
  return h('div', { className: 'fleet-task-groups' }, groups.filter((group) => group.tasks.length > 0).map((group) => {
    const count = h('span', { key: 'n', className: 'fleet-group-n' }, String(group.tasks.length))
    if (group.key === 'archived') {
      const open = props.showArchived === true
      return h('details', {
        key: 'g:archived',
        className: 'fleet-task-group',
        'data-group': 'archived',
        open,
        onToggle: (event: any) => {
          const next = event?.currentTarget?.open === true
          if (next !== open) props.onToggleArchived?.()
        },
      }, [
        h('summary', { key: 'h', className: 'fleet-group-head', title: '归档只是折叠：卡片与证据都还在，可展开查看' }, [
          h('span', { key: 't' }, group.label),
          count,
        ]),
        ...group.tasks.map(renderCard),
      ])
    }
    return h('div', { key: 'g:' + group.key, className: 'fleet-task-group', 'data-group': group.key }, [
      h('div', { key: 'h', className: 'fleet-group-head', title: group.key === 'stale'
        ? 'worker 回合已结束、卡未更新：先看它在等谁，再决定催办/接管/归档'
        : undefined }, [
        h('span', { key: 't' }, group.label),
        count,
      ]),
      ...group.tasks.map(renderCard),
    ])
  }))
}

class SlotBoundary extends React.Component<{ children: unknown; fallback: unknown }, { error?: Error }> {  constructor(props: { children: unknown; fallback: unknown }) {
    super(props)
    this.state = {}
  }
  static getDerivedStateFromError(error: Error): { error: Error } { return { error } }
  componentDidCatch(error: Error): void { console.error('[dsh-fleet] conversation factory failed:', error) }
  render(): unknown {
    if (this.state.error !== undefined) return this.props.fallback
    return this.props.children
  }
}

function useSessionsSnapshot(): SessionSummary[] {
  const service = ctxRef.current?.sessions
  const subscribe = React.useCallback((listener: () => void) => {
    const unsubscribe = service?.list.subscribe(listener)
    return () => { unsubscribe?.() }
  }, [service])
  const getSnapshot = React.useCallback(() => service?.list.getSnapshot(), [service])
  const snapshot = React.useSyncExternalStore(subscribe, getSnapshot, getSnapshot)
  const byId = (snapshot?.byId ?? {}) as Record<string, SessionSummary>
  return Object.keys(byId).map((id) => byId[id])
}

function pickInitialSelection(): string | undefined {
  try {
    const stored = window.localStorage.getItem(SELECTED_KEY)
    if (stored !== null && stored !== '') return stored
  } catch { /* private mode */ }
  return undefined
}

const COMMANDER_KEY = 'dsh-fleet:commander'
/** Pane widths are per-browser view state, not host state. */
const LEFT_WIDTH_KEY = 'dsh-fleet:left-width'
const RIGHT_WIDTH_KEY = 'dsh-fleet:right-width'
const DEFAULT_LEFT_W = 280
const DEFAULT_RIGHT_W = 420
const MIN_PANE_W = 180
const MIN_CENTER_W = 380

function readPaneWidth(key: string, fallback: number): number {
  try {
    const raw = Number(window.localStorage.getItem(key))
    if (Number.isFinite(raw) && raw >= MIN_PANE_W) return Math.min(1200, raw)
  } catch { /* private mode */ }
  return fallback
}

function writePaneWidth(key: string, value: number): void {
  try { window.localStorage.setItem(key, String(Math.round(value))) } catch { /* private mode */ }
}

function readCommanderId(): string | undefined {
  try {
    const stored = window.localStorage.getItem(COMMANDER_KEY)
    if (stored !== null && stored !== '') return stored
  } catch { /* private mode */ }
  return undefined
}

function persistCommander(id: string): void {
  try { window.localStorage.setItem(COMMANDER_KEY, id) } catch { /* private mode */ }
}

function commanderTitle(sessions: SessionSummary[], id: string): string | undefined {
  const key = sessionIdKey(id)
  const session = sessions.find((candidate) => sessionIdKey(candidate.id) === key)
  if (session === undefined) return undefined
  return session.displayTitle !== undefined && session.displayTitle !== '' ? session.displayTitle : session.id.slice(0, 12)
}

/** Remember the commander on the host too, so reloads and panels agree. */
function persistCommanderRemote(id: string): void {
  try {
    fetch('/fleet/api/state', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ commanderSessionId: id }),
    }).catch(() => { /* best effort: localStorage still has it */ })
  } catch { /* no fetch in tests */ }
}

/**
 * Terminal 409s from /fleet/api/briefing mean different things: no live agent
 * (worth a short retry while the session warms up) vs an inject failure that
 * must be shown as-is.
 */
function isRetryableInjectionFailure(status: number, serverError: unknown): boolean {
  if (status !== 409) return false
  return typeof serverError === 'string' && /no live agent|already pending|already in progress/i.test(serverError)
}

function injectionFailureMessage(status: number, serverError: unknown): string {
  const message = typeof serverError === 'string' && serverError !== '' ? serverError : 'HTTP ' + String(status)
  if (status === 409 && /no live agent/i.test(message)) {
    return '该会话没有活动 agent：先在左栏打开它，再启动指挥台'
  }
  return message
}

function PreviewDrawer(props: { preview: FleetPreview; onClose: () => void }): unknown {
  const preview = props.preview
  const name = preview.path.split(/[\\/]/).pop() ?? preview.path
  const copy = (): void => {
    try {
      void navigator.clipboard?.writeText(preview.path).catch(() => {})
    } catch {
      /* clipboard unavailable: the path is already selectable */
    }
  }
  const message = preview.kind === 'loading' ? '正在读取文件…' : (preview.message ?? '')
  const body = preview.kind === 'image'
    ? h('img', { className: 'fleet-preview-image', src: preview.url, alt: name })
    : preview.kind === 'text'
      ? h('pre', { className: 'fleet-preview-text' }, preview.text)
      : preview.kind === 'markdown'
        ? h('div', { className: 'fleet-preview-md', dangerouslySetInnerHTML: { __html: renderMarkdown(preview.text ?? '', preview.path) } })
        : h('div', { className: 'fleet-preview-msg' }, [
          h('div', { key: 'm' }, message),
          preview.kind === 'loading' ? null : h('div', { key: 'h', style: { marginTop: 8 } },
            preview.url === ''
              ? '可点上方「复制路径」，在编辑器或资源管理器中打开。'
              : '如果内嵌预览不可用，可点下面的文件路由链接，或用上方「复制路径」在本机打开。'),
          preview.url !== '' ? h('div', { key: 'l', style: { marginTop: 8 } },
            h('a', { className: 'fleet-preview-link', href: preview.url, target: '_blank', rel: 'noopener noreferrer' }, '在文件路由中打开 / 另存')) : null,
        ])
  return h('div', {
    className: 'fleet-preview-mask',
    role: 'dialog',
    'aria-modal': 'true',
    'aria-label': '文件预览：' + name,
    onClick: (event: { target: unknown; currentTarget: unknown }) => { if (event.target === event.currentTarget) props.onClose() },
  }, [
    h('div', { key: 'panel', className: 'fleet-preview-panel' }, [
      h('div', { key: 'head', className: 'fleet-preview-head' }, [
        h('span', { key: 'n', className: 'fleet-preview-name', title: preview.path }, name),
        h('span', { key: 'p', className: 'fleet-preview-path', title: preview.path }, preview.path),
        h('button', { key: 'c', type: 'button', className: 'fleet-preview-btn', onClick: copy, title: '复制完整路径' }, '复制路径'),
        h('button', { key: 'x', type: 'button', className: 'fleet-preview-btn', onClick: props.onClose, title: '关闭预览' }, '关闭'),
      ]),
      h('div', { key: 'body', className: 'fleet-preview-body' }, body),
    ]),
  ])
}

function FleetPanel(props: PanelProps): unknown {
  ensureStyle()
  const sessions = useSessionsSnapshot()
  const [filter, setFilter] = React.useState('all') as [string, (next: string) => void]
  const [view, setView] = React.useState('tasks') as [string, (next: string) => void]
  /** N8: archived cards are hidden by default; the toggle reverses that per view. */
  const [showArchived, setShowArchived] = React.useState(false) as [boolean, (next: boolean) => void]
  const [archiveHours, setArchiveHours] = React.useState(DEFAULT_ARCHIVE_HOURS) as [number, (next: number) => void]
  const [tasks, setTasks] = React.useState([] as FleetTask[])
  /** R1/R3/R5: host pending summary, rendered as the pinned banner. */
  const [pendingItems, setPendingItems] = React.useState([] as PendingItem[])
  const [selected, setSelected] = React.useState(pickInitialSelection() ?? props.sessionId) as [string | undefined, (next?: string) => void]
  const [detailOpen, setDetailOpen] = React.useState(false) as [boolean, (next: boolean) => void]
  // 右栏两个页签：任务详情 / 小说阅读（小说不依赖任何会话选择）
  const [rightTab, setRightTab] = React.useState((() => {
    try { return localStorage.getItem('fleet.right.tab') === 'novel' ? 'novel' : 'detail' } catch { return 'detail' }
  })()) as ['detail' | 'novel', (next: 'detail' | 'novel') => void]
  const rightOpen = detailOpen || rightTab === 'novel'
  // 宿主给主面板的高度可能不是定值（外层 flex/auto 高度），height:100% 会失效导致内部无法滚动。
  // 这里按最近的“有高度”的祖先显式钉住根节点像素高度，并在窗口尺寸变化时重算。
  const rootRef = React.useRef(null as any)
  React.useEffect(() => {
    const fit = (): void => {
      const el = rootRef.current
      if (el === null || el === undefined) return
      let p = el.parentElement as any
      while (p !== null && p !== undefined && (p.clientHeight || 0) <= 0) p = p.parentElement
      const h = p === null || p === undefined ? 0 : p.clientHeight
      if (h > 0) el.style.height = String(h) + 'px'
    }
    fit()
    window.addEventListener('resize', fit)
    return () => window.removeEventListener('resize', fit)
  }, [])
  const [workerRef, setWorkerRef] = React.useState(undefined) as [SessionReference | undefined, (next?: SessionReference) => void]
  const [commanderRef, setCommanderRef] = React.useState(undefined) as [SessionReference | undefined, (next?: SessionReference) => void]
  const [commanderBindFailed, setCommanderBindFailed] = React.useState(false) as [boolean, (next: boolean) => void]
  const [workerBindFailed, setWorkerBindFailed] = React.useState(false) as [boolean, (next: boolean) => void]
  const [workerParentId, setWorkerParentId] = React.useState(undefined as string | undefined)
  const [injection, setInjection] = React.useState({ state: 'idle', message: '' } as InjectionSlot)
  const [commanderId, setCommanderId] = React.useState(readCommanderId()) as [string | undefined, (next?: string) => void]
  const [briefingVersion, setBriefingVersion] = React.useState(undefined as string | undefined)
  const [injectedVersions, setInjectedVersions] = React.useState({} as Record<string, string>)
  /** Clicking 「启动指挥台」 without a commander must explain itself, not be a dead button. */
  const [commanderHint, setCommanderHint] = React.useState(false) as [boolean, (next: boolean) => void]
  /** Sessions the operator took off the left column (the conversations keep running). */
  const [hidden, setHidden] = React.useState([] as string[])
  /** Drag-resizable columns: left list and right detail pane. */
  const [leftWidth, setLeftWidth] = React.useState(() => readPaneWidth(LEFT_WIDTH_KEY, DEFAULT_LEFT_W))
  const [rightWidth, setRightWidth] = React.useState(() => readPaneWidth(RIGHT_WIDTH_KEY, DEFAULT_RIGHT_W))
  const [draggingSide, setDraggingSide] = React.useState('') as [string, (next: string) => void]

  /** File preview drawer. The host right-sidebar preview is unusable while a
   *  main panel is active (sidebarRight has no session surface), so Fleet
   *  renders the file itself through the host /api/file route. */
  const [preview, setPreview] = React.useState(null as FleetPreview | null)
  React.useEffect(() => {
    previewOpener = (path: string) => openFleetPreview(path, setPreview)
    return () => {
      previewOpener = undefined
      closeFleetPreview()
    }
  }, [])

  // Recover the commander pointer + injection history from the host, so a fresh
  // mount shows 「已注入」instead of offering the same briefing again.
  React.useEffect(() => {
    let cancelled = false
    fetch('/fleet/api/state', { headers: { accept: 'application/json' } })
      .then((response) => (response.ok ? response.json() : undefined))
      .then((data) => {
        if (cancelled || data === undefined || data.ok !== true) return
        const state = data.state !== null && typeof data.state === 'object' ? data.state : {}
        const version = typeof data.briefingVersion === 'string' ? data.briefingVersion : undefined
        if (version !== undefined) setBriefingVersion(version)
        const rawBriefings = state.briefings !== null && typeof state.briefings === 'object' ? state.briefings : {}
        const nextVersions: Record<string, string> = {}
        for (const [id, record] of Object.entries(rawBriefings as Record<string, unknown>)) {
          const recordVersion = (record as { version?: unknown } | null)?.version
          if (typeof recordVersion === 'string') nextVersions[id] = recordVersion
        }
        setInjectedVersions(nextVersions)
        setTasks(normalizeTasks(state.tasks))
        setPendingItems(normalizePending(data.pending))
        setHidden(normalizeHidden(state.hiddenSessions))
        if (typeof data.archiveHours === 'number' && Number.isFinite(data.archiveHours) && data.archiveHours >= 0) {
          setArchiveHours(data.archiveHours)
        }
        if (typeof state.commanderSessionId === 'string' && state.commanderSessionId !== '' && commanderId === undefined) {
          // Mount-only fallback: a reload with no local pointer adopts the host copy.
          persistCommander(state.commanderSessionId)
          setCommanderId(state.commanderSessionId)
        }
      })
      .catch(() => { /* host route missing: fall back to localStorage */ })
    return () => { cancelled = true }
  }, [])

  // Task table is written by the host when it parses a report; poll it lightly
  // (5s) so the left column stays current without an extra streaming channel.
  React.useEffect(() => {
    let cancelled = false
    const load = (): void => {
      fetch('/fleet/api/state', { headers: { accept: 'application/json' } })
        .then((response) => (response.ok ? response.json() : undefined))
        .then((data) => {
          if (cancelled || data === undefined || data.ok !== true) return
          const state = data.state !== null && typeof data.state === 'object' ? data.state : {}
          setTasks(normalizeTasks(state.tasks))
          setPendingItems(normalizePending(data.pending))
          setHidden(normalizeHidden(state.hiddenSessions))
          if (typeof data.archiveHours === 'number' && Number.isFinite(data.archiveHours) && data.archiveHours >= 0) {
            setArchiveHours(data.archiveHours)
          }
        })
        .catch(() => { /* keep the last good table */ })
    }
    const timer = window.setInterval(load, 5000)
    return () => { cancelled = true; window.clearInterval(timer) }
  }, [])

  /** Bind the pinned commander conversation (center pane) to a retained session. */
  React.useEffect(() => {
    const ctx = ctxRef.current
    if (commanderId === undefined || typeof ctx?.sessions.retain !== 'function') {
      setCommanderRef(undefined)
      setCommanderBindFailed(false)
      return
    }
    const reference = tryRetain(ctx, commanderId)
    if (reference === undefined) {
      setCommanderRef(undefined)
      setCommanderBindFailed(true)
      return
    }
    setCommanderRef(reference)
    setCommanderBindFailed(false)
    return () => { try { reference.release?.() } catch { /* already released */ } }
  }, [commanderId])

  const effectiveCommander = commanderId
  const commanderMissing = isSessionMissing(effectiveCommander, sessions.map((session) => session.id))
  const commanderBroken = commanderBindFailed || commanderMissing
  const alreadyInjected = effectiveCommander !== undefined
    && briefingVersion !== undefined
    && injectedVersions[effectiveCommander] === briefingVersion
  const injectionView = resolveInjectionView(injection, effectiveCommander, alreadyInjected)
  const canBindCenter = shouldBindCenter(
    effectiveCommander,
    typeof props.SessionProvider === 'function',
    typeof ctxRef.current?.sessions.retain === 'function',
  )

  const INJECTION_ATTEMPTS = 6
  const injectBriefing = async (sessionId: string, forceReinject: boolean): Promise<void> => {
    setInjection({ targetId: sessionId, state: 'sending', message: '' })
    for (let attempt = 0; attempt < INJECTION_ATTEMPTS; attempt += 1) {
      try {
        const response = await fetch('/fleet/api/briefing', {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify(forceReinject ? { sessionId, force: true } : { sessionId }),
        })
        const data = await response.json().catch(() => ({}))
        if (response.ok) {
          const version = typeof data.version === 'string' ? data.version : undefined
          if (version !== undefined) {
            // Merge the fresh record locally: the server now treats this session as
            // injected for this version, so the button must too without a reload.
            setBriefingVersion((current) => current ?? version)
            setInjectedVersions((current) => ({ ...current, [sessionId]: version }))
          }
          setInjection({
            targetId: sessionId,
            state: 'ok',
            message: data.injected === false
              ? '该版本简报已注入过，无需重复'
              : forceReinject ? '已重新注入总监工简报' : '总监工简报已注入',
          })
          return
        }
        // 409 while warming up / another request is in flight: retry briefly.
        if (isRetryableInjectionFailure(response.status, data.error) && attempt < INJECTION_ATTEMPTS - 1) {
          await new Promise((resolve) => window.setTimeout(resolve, 1200))
          continue
        }
        setInjection({
          targetId: sessionId,
          state: 'error',
          message: injectionFailureMessage(response.status, data.error),
        })
        return
      } catch (error) {
        if (attempt === INJECTION_ATTEMPTS - 1) {
          setInjection({
            targetId: sessionId,
            state: 'error',
            message: error instanceof Error ? error.message : String(error),
          })
          return
        }
        await new Promise((resolve) => window.setTimeout(resolve, 1200))
      }
    }
  }

  /** Pin a session as the main conversation: open it, remember it, re-enter Fleet. */
  const pinCommander = (id: string): void => {
    setCommanderHint(false)
    setCommanderId(id)
    persistCommander(id)
    persistCommanderRemote(id)
    focusSession(id, { select: false })
  }

  const startCommander = (): void => {
    if (effectiveCommander === undefined) {
      // Stay clickable so the button can say WHY it cannot inject yet. The error
      // slot alone cannot surface this: with no commander the injection view is
      // "idle", so it would fall back to the normal label and show nothing.
      setCommanderHint(true)
      return
    }
    setCommanderHint(false)
    injectBriefing(effectiveCommander, alreadyInjected)
  }

  // B'': bind the selected worker session through the host's own SessionProvider
  // (materialized because the `main` registration declares session children).
  React.useEffect(() => {
    const ctx = ctxRef.current
    let cancelled = false
    let reference: SessionReference | undefined
    if (!detailOpen || selected === undefined || typeof ctx?.sessions.retain !== 'function') {
      setWorkerRef(undefined)
      setWorkerBindFailed(false)
      return
    }
    setWorkerRef(undefined)
    setWorkerBindFailed(false)
    void (async () => {
      reference = await retainWorkerSession(selected, workerParentId)
      if (cancelled) {
        try { reference?.release?.() } catch { /* already released */ }
        return
      }
      if (reference === undefined) {
        setWorkerBindFailed(true)
        return
      }
      setWorkerRef(reference)
    })()
    return () => {
      cancelled = true
      try { reference?.release?.() } catch { /* already released */ }
    }
  }, [detailOpen, selected, workerParentId])

  /**
   * Persist the sidebar removals. This is view state only: the session (and any
   * agent running in it) is untouched, so a mistaken removal is always reversible
   * with 「恢复全部」.
   */
  const persistHidden = (next: string[]): void => {
    setHidden(next)
    try {
      fetch('/fleet/api/state', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ hiddenSessions: next }),
      }).catch(() => { /* the 5s poll reconciles the stored list */ })
    } catch { /* no fetch in tests */ }
  }

  const removeSession = (id: string): void => {
    const key = sessionIdKey(id)
    if (hidden.some((item) => sessionIdKey(item) === key)) return
    persistHidden([...hidden, key])
    if (selected !== undefined && sessionIdKey(selected) === key) setDetailOpen(false)
  }

  const restoreSessions = (): void => { persistHidden([]) }

  /**
   * Delete task cards. The task table lives in state.json and is presentation
   * only: the conversations and their reports are untouched, and a future report
   * for the same id simply re-appears.
   */
  const persistTasks = (next: FleetTask[]): void => {
    setTasks(next)
    try {
      fetch('/fleet/api/state', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ tasks: next }),
      }).catch(() => { /* the 5s poll reconciles the stored list */ })
    } catch { /* no fetch in tests */ }
  }

  const removeTask = (id: string): void => { persistTasks(tasks.filter((task) => task.id !== id)) }

  /**
   * Archive finished cards instead of deleting them (contextmatrix: archive is
   * a view, not a delete). The host timer does the same automatically after
   * `archiveHours`; this button is the manual shortcut, and every card stays in
   * state.json, reachable through 「显示归档」.
   */
  const archiveDoneTasks = (): void => {
    const now = new Date().toISOString()
    const next = tasks.map((task) => (
      isTerminalStatus(task.status)
        && typeof task.userConfirmedAt === 'string' && task.userConfirmedAt !== ''
        && !(typeof task.archivedAt === 'string' && task.archivedAt !== '')
        ? { ...task, archivedAt: now }
        : task
    ))
    persistTasks(next)
  }

  /**
   * Drag a column divider. Listeners live on the document so the drag keeps
   * working when the pointer leaves the 9px handle; widths persist per browser.
   */
  const beginResize = (side: 'left' | 'right') => (event: any): void => {
    if (event?.button !== undefined && event.button !== 0) return
    event?.preventDefault?.()
    const startX = typeof event?.clientX === 'number' ? event.clientX : 0
    const startWidth = side === 'left' ? leftWidth : rightWidth
    const storeKey = side === 'left' ? LEFT_WIDTH_KEY : RIGHT_WIDTH_KEY
    const viewport = typeof window.innerWidth === 'number' && window.innerWidth > 0 ? window.innerWidth : 1400
    const maxWidth = Math.max(MIN_PANE_W, viewport - MIN_CENTER_W - MIN_PANE_W)
    let latest = startWidth
    setDraggingSide(side)
    try { document.body.style.userSelect = 'none' } catch { /* no body in tests */ }
    const onMove = (moveEvent: any): void => {
      const clientX = typeof moveEvent?.clientX === 'number' ? moveEvent.clientX : startX
      const raw = side === 'left' ? startWidth + (clientX - startX) : startWidth - (clientX - startX)
      latest = Math.max(MIN_PANE_W, Math.min(maxWidth, raw))
      if (side === 'left') setLeftWidth(latest)
      else setRightWidth(latest)
    }
    const onUp = (): void => {
      document.removeEventListener('mousemove', onMove)
      document.removeEventListener('mouseup', onUp)
      try { document.body.style.userSelect = '' } catch { /* no body in tests */ }
      setDraggingSide('')
      writePaneWidth(storeKey, latest)
    }
    document.addEventListener('mousemove', onMove)
    document.addEventListener('mouseup', onUp)
  }

  const resetPaneWidth = (side: 'left' | 'right'): void => {
    if (side === 'left') {
      setLeftWidth(DEFAULT_LEFT_W)
      writePaneWidth(LEFT_WIDTH_KEY, DEFAULT_LEFT_W)
    } else {
      setRightWidth(DEFAULT_RIGHT_W)
      writePaneWidth(RIGHT_WIDTH_KEY, DEFAULT_RIGHT_W)
    }
  }

  const resizeHandle = (side: 'left' | 'right'): unknown => h('div', {
    key: 'split-' + side,
    className: 'fleet-splitter',
    'data-side': side,
    'data-dragging': draggingSide === side ? 'true' : 'false',
    role: 'separator',
    'aria-orientation': 'vertical',
    'aria-label': side === 'left' ? '拖动调整左栏宽度' : '拖动调整右栏宽度',
    title: '拖动调整栏宽；双击恢复默认',
    style: side === 'left'
      ? { left: String(Math.round(leftWidth)) + 'px' }
      : { right: String(Math.round(rightWidth)) + 'px' },
    onMouseDown: beginResize(side),
    onDoubleClick: () => resetPaneWidth(side),
  })

  const select = (id: string): void => {
    if (detailOpen && selected === id) {
      setDetailOpen(false)
      return
    }
    setSelected(id)
    setDetailOpen(true)
    try { window.localStorage.setItem(SELECTED_KEY, id) } catch { /* private mode */ }
  }

  const closeDetail = (): void => { setDetailOpen(false) }
  const persistRightTab = (tab: 'detail' | 'novel'): void => {
    try { localStorage.setItem('fleet.right.tab', tab) } catch { /* private mode */ }
  }

  const openTask = (task: FleetTask): void => {
    // worker 绑定优先；没有绑定时回退汇报人会话（老汇报缺「会话」字段，或绑定被
    // 宿主清洗掉）。回退只在会话快照里确实有该会话时才 select：右栏随后会拿这个
    // id 去 `sessions.retain`，未知 id 只会抛 "sessions.retain: unknown session"。
    const plan = planTaskOpen(task, sessions)
    if (plan === undefined) {
      console.warn('[dsh-fleet] task card has no openable session:', task.id)
      return
    }
    // worker 绑定用汇报人做父地址；回退到汇报人自己时它就是父，不再自指。
    setWorkerParentId(plan.parentId)
    select(plan.sessionId)
  }

  const fallback = h('div', { className: 'fleet-warn' },
    '宿主没有提供 conversation.content Factory，无法嵌入原生主对话。\n' +
    '请回到原生会话页继续（点左侧会话卡片或侧边栏）。')

  const centerHint = h('div', { className: 'fleet-warn' },
    '未指定主对话。点左栏任意会话上的「主」把它设为主对话；\n' +
    '中栏只显示这个会话，「启动指挥台」也只向它注入简报。')

  let center: unknown
  if (effectiveCommander === undefined) {
    center = centerHint
  } else if (commanderBroken) {
    // A deleted session or a rejected retain must be visible, not an endless
    // 「正在绑定…」. Give the user a way out and a pointer to re-pick.
    center = h('div', { className: 'fleet-warn' },
      '已设主对话当前不可用（会话可能已被删除，或宿主拒绝绑定）。\n' +
      '点左栏任意会话上的「主」重新指定主对话；也可以先打开它的原生页面。',
      h('div', { style: { marginTop: 8 } }, h('button', {
        type: 'button',
        className: 'fleet-filter',
        style: { width: 'auto', padding: '4px 10px' },
        onClick: () => { if (effectiveCommander !== undefined) focusSession(effectiveCommander, { reenter: false }) },
      }, '打开主对话原页')))
  } else if (typeof props.renderFactorySlot !== 'function') {
    center = fallback
  } else {
    try {
      const factory = () => props.renderFactorySlot?.('conversation.content', {
        variant: 'embedded',
        phase: 'active',
        hero: false,
      })
      if (canBindCenter && commanderRef !== undefined) {
        // Same construction as the worker pane: SessionProvider binds the exact
        // session we inject into, so visible conversation == injection target.
        center = h(props.SessionProvider, { session: commanderRef }, h(SlotBoundary, { fallback },
          h('div', { style: { height: '100%', minHeight: 0, display: 'flex', flexDirection: 'column' } }, factory())))
      } else if (canBindCenter) {
        center = h('div', { className: 'fleet-empty' }, '正在绑定主对话…')
      } else {
        center = h('div', { className: 'fleet-warn' },
          '无法把中栏绑定到已设主对话（宿主未提供 SessionProvider 或 sessions.retain）。\n' +
          '可点下面按钮打开该会话的原生页面，在那里继续；想回到指挥台再点 ⚑Fleet。',
          h('div', { style: { marginTop: 8 } }, h('button', {
            type: 'button',
            className: 'fleet-filter',
            style: { width: 'auto', padding: '4px 10px' },
            // Stay on the native page: re-entering here would just show the same
            // unbindable center pane again.
            onClick: () => { if (effectiveCommander !== undefined) focusSession(effectiveCommander, { reenter: false }) },
          }, '打开主对话原页')))
      }
    } catch (error) {
      console.error('[dsh-fleet] embedding the conversation failed:', error)
      center = h('div', { className: 'fleet-warn' }, '嵌入原生对话失败：' + (error instanceof Error ? error.message : String(error)))
    }
  }

  const selectedSession = selected === undefined
    ? undefined
    : sessions.find((s) => sessionIdKey(s.id) === sessionIdKey(selected))
  const selectedState = selectedSession === undefined ? 'idle' : sessionState(selectedSession)
  const selectedTitle = selectedSession === undefined
    ? (selected === undefined ? '' : selected.slice(0, 12))
    : (selectedSession.displayTitle !== undefined && selectedSession.displayTitle !== '' ? selectedSession.displayTitle : selectedSession.id.slice(0, 12))

  // A task whose reporter is the pinned commander points at the very session the
  // center column already renders. Embedding `conversation.content` a second time
  // would mount a second composer for the same session, so the right column shows
  // the identity instead of stealing the input box.
  const rightPaneIsCommander = selected !== undefined
    && effectiveCommander !== undefined
    && sessionIdKey(selected) === sessionIdKey(effectiveCommander)

  /**
   * React only calls a component's own try/catch while BUILDING an element; a
   * descendant that throws during render unwinds to the nearest error boundary.
   * The embedded conversation is host code, so the right column needs a real
   * boundary (same mechanism the center pane already uses) or the whole panel —
   * composer included — is unmounted.
   */
  const detailBoundaryFallback = h('div', { className: 'fleet-warn' },
    '该会话的原生视图渲染失败（宿主 slot 抛错），右栏已收起这块内容。\n'
    + '可以先打开它的原生页继续，面板本身和输入框不受影响。',
    h('div', { style: { marginTop: 8 } }, h('button', {
      type: 'button',
      className: 'fleet-filter',
      style: { width: 'auto', padding: '4px 10px' },
      onClick: () => { if (selected !== undefined) focusSession(selected, { reenter: false }) },
    }, '打开该会话原页')))

  const detailBody = (): unknown => {
    if (rightPaneIsCommander) {
      return h('div', { className: 'fleet-empty' },
        '该任务指向的会话就是中栏「主对话」本身（同一会话）。右栏不再重复嵌入，'
        + '否则同一个会话会挂两个输入框，宿主 composer 会被抢掉。\n可以直接在中栏继续对话。',
        h('div', { style: { marginTop: 8 } }, h('button', {
          type: 'button',
          className: 'fleet-filter',
          style: { width: 'auto', padding: '4px 10px' },
          onClick: () => { if (selected !== undefined) focusSession(selected, { reenter: false }) },
        }, '打开该会话原页')))
    }
    if (workerBindFailed) {
      return h('div', { className: 'fleet-warn' },
        '无法把该 worker 会话内联绑定到右栏（宿主拒绝 retain；Agent Teams 子会话常见）。',
        h('div', { style: { marginTop: 8 } }, h('button', {
          type: 'button',
          className: 'fleet-filter',
          style: { width: 'auto', padding: '4px 10px' },
          onClick: () => { if (selected !== undefined) void openWorkerNative(selected, workerParentId).catch(() => {}) },
        }, '在原生侧打开 worker 会话')))
    }
    if (workerRef === undefined) {
      return h('div', { className: 'fleet-empty' }, '正在绑定该会话的原生视图…')
    }
    if (typeof props.renderFactorySlot !== 'function' || typeof props.SessionProvider !== 'function') {
      return h('div', { className: 'fleet-warn' },
        '宿主未注入 SessionProvider / conversation.content Factory，无法内联该会话的原生视图。\n' +
        '可以点下面按钮切到它的原生页面，之后点 ⚑Fleet 回来。',
        h('div', { style: { marginTop: 8 } }, h('button', {
          type: 'button',
          className: 'fleet-filter',
          style: { width: 'auto', padding: '4px 10px' },
          // Same as the center fallback: stay on the native page instead of
          // bouncing straight back into Fleet (which cannot bind this session).
          onClick: () => { if (selected !== undefined) focusSession(selected, { reenter: false }) },
        }, '打开原会话')))
    }
    let factory: unknown
    try {
      factory = props.renderFactorySlot('conversation.content', { variant: 'embedded', phase: 'active', hero: false })
    } catch (error) {
      console.error('[dsh-fleet] worker conversation factory failed:', error)
      return h('div', { className: 'fleet-warn' }, '渲染 worker 原生对话失败：' + (error instanceof Error ? error.message : String(error)))
    }
    const inner = h('div', {
      key: 'inner',
      style: { height: '100%', minHeight: 0, display: 'flex', flexDirection: 'column' },
    }, [
      h('div', {
        key: 'body',
        style: { flex: '1 1 auto', minHeight: 0, overflow: 'hidden', display: 'flex', flexDirection: 'column' },
      }, factory),
    ])
    return h(props.SessionProvider, { session: workerRef },
      h(SlotBoundary, { fallback: detailBoundaryFallback }, inner))
  }

  /** The right column must never throw into the panel root (that unmounts Fleet). */
  const renderDetail = (): unknown => containRender('右栏渲染失败', detailBody)

  const hiddenSet = new Set(hidden.map(sessionIdKey))
  // Removed cards leave the fleet list immediately; tasks still resolve their
  // worker title through the full session snapshot. Compare canonical ids so a
  // hidden entry written with the other session- spelling still matches.
  const visibleSessions = sessions.filter((session) => !hiddenSet.has(sessionIdKey(session.id)))
  const pending = visibleSessions.filter((s) => sessionState(s) === 'pending').length
  const running = visibleSessions.filter((s) => sessionState(s) === 'running').length
  const taskGroups = groupTasks(tasks, { archiveHours })
  const taskGroupCount = (key: string): number => {
    const group = taskGroups.find((candidate) => candidate.key === key)
    return group === undefined ? 0 : group.tasks.length
  }
  const archivedDone = taskGroupCount('archived')
  const allVisible = tasks.length - archivedDone

  // The link fallback and the "open file for this session" resolution need the
  // latest render inputs, and their handlers live outside React's props flow.
  activeSessions = sessions
  activeSessionId = selected ?? effectiveCommander

  return h('div', {
    ref: rootRef,
    className: 'fleet-root',
    'data-fleet-panel': 'root',
    'data-detail': rightOpen ? 'open' : 'closed',
    style: {
      '--fleet-left-w': String(Math.round(leftWidth)) + 'px',
      '--fleet-right-w': String(Math.round(rightWidth)) + 'px',
    },
  }, [
    resizeHandle('left'),
    h('aside', { key: 'left', className: 'fleet-col fleet-left' }, [
      h('div', { key: 'head', className: 'fleet-head' }, [
        h('h2', { key: 'h' }, 'Fleet · 指挥台'),
        h('span', { key: 'v', className: 'f-count', title: '客户端构建标记：刷新后数字变了说明刷新即可加载新客户端' }, CLIENT_BUILD_TAG),
        h('span', { key: 'n', className: 'f-count' }, String(view === 'tasks' ? allVisible : visibleSessions.length)),
        h('button', {
          key: 'novel', type: 'button', className: 'fleet-filter',
          title: '打开小说阅读（右侧栏）',
          onClick: () => { setRightTab('novel'); persistRightTab('novel'); setDetailOpen(true) },
        }, '📖'),
        h('span', { key: 's', className: 'f-spacer' }),
        h('span', { key: 'r', className: 'f-count', title: '运行中 / 待确认' }, running + ' 跑 · ' + pending + ' 等'),
      ]),
      h('div', { key: 'seg', className: 'fleet-seg' }, [
        h('button', { key: 'tasks', type: 'button', className: 'fleet-filter', 'data-on': view === 'tasks' ? 'true' : 'false', onClick: () => setView('tasks') }, '任务 ' + String(allVisible)),
        h('button', { key: 'sessions', type: 'button', className: 'fleet-filter', 'data-on': view === 'sessions' ? 'true' : 'false', onClick: () => setView('sessions') }, '会话 ' + String(visibleSessions.length)),
      ]),
      ...(view === 'tasks'
        ? [
          h('div', { key: 'filters', className: 'fleet-filters fleet-group-summary' }, [
            h('span', { key: 'counts', className: 'fleet-group-summary-text', title: '按生命周期分组：正在跑 / 待我决策 / 疑似卡住 / 已完成(今日) / 归档' },
              '跑 ' + String(taskGroupCount('running'))
              + ' · 决策 ' + String(taskGroupCount('decision'))
              + ' · 疑似 ' + String(taskGroupCount('stale'))
              + ' · 今日 ' + String(taskGroupCount('doneToday'))
              + ' · 归档 ' + String(archivedDone)),
            h('button', {
              key: 'archived',
              type: 'button',
              className: 'fleet-filter',
              'data-on': showArchived ? 'true' : 'false',
              title: '归档只是折叠：卡片和证据仍在；展开后可查看',
              onClick: () => setShowArchived(!showArchived),
            }, showArchived ? '收起归档' : '展开归档'),
            h('button', {
              key: 'archive-done',
              type: 'button',
              className: 'fleet-filter',
              title: '把已通过/失败/暂停的卡归档（只移出默认列表，不删数据）',
              onClick: archiveDoneTasks,
            }, '归档已完成'),
          ]),
          h('div', { key: 'scroll', className: 'fleet-scroll' }, h(TaskList, {
            tasks,
            sessions,
            filter: 'all',
            archiveHours,
            commanderSessionId: effectiveCommander,
            total: tasks.length,
            showArchived,
            onToggleArchived: () => setShowArchived(!showArchived),
            onOpen: openTask,
            onRemove: removeTask,
          })),
        ]
        : [
          h('div', { key: 'filters', className: 'fleet-filters' }, [
            h('button', { key: 'all', type: 'button', className: 'fleet-filter', 'data-on': filter === 'all' ? 'true' : 'false', onClick: () => setFilter('all') }, '全部'),
            h('button', { key: 'run', type: 'button', className: 'fleet-filter', 'data-on': filter === 'running' ? 'true' : 'false', onClick: () => setFilter('running') }, '运行中'),
            h('button', { key: 'pend', type: 'button', className: 'fleet-filter', 'data-on': filter === 'pending' ? 'true' : 'false', onClick: () => setFilter('pending') }, '待确认'),
          ]),
          h('div', { key: 'scroll', className: 'fleet-scroll' }, h(SessionGroups, {
            sessions: visibleSessions,
            selected,
            filter,
            onSelect: select,
            onPin: pinCommander,
            onRemove: removeSession,
          })),
          hidden.length > 0
            ? h('div', { key: 'hidden', className: 'fleet-hidden-bar' }, [
              h('span', { key: 't' }, '已隐藏 ' + String(hidden.length) + ' 个（会话仍在运行）'),
              h('button', { key: 'r', type: 'button', className: 'fleet-filter', onClick: restoreSessions }, '全部恢复'),
            ])
            : null,
        ]),
      h('div', { key: 'foot', className: 'fleet-foot' },
        '任务页可按 进行中/待拍板/已完成 过滤；点任务 → 右栏原生会话；卡片带执行者/备注/证据/来源徽标。'
        + '「显示归档」可查看已归档卡（只折叠，不删数据）。'
        + (archivedDone > 0 ? ' 当前已归档 ' + String(archivedDone) + ' 张（终态超过 ' + String(archiveHours) + 'h 自动归档）。' : '')),
    ]),
    h('section', { key: 'center', className: 'fleet-col fleet-center' }, [
      h('div', { key: 'head', className: 'fleet-center-head' }, [
        h('h2', { key: 'h' }, '主对话'),
        h('span', {
          key: 'p',
          className: 'fleet-pill',
          title: effectiveCommander === undefined ? '未指定主对话' : '已设主对话：' + effectiveCommander,
        },
          effectiveCommander === undefined
            ? '未指定 · 点左栏「主」'
            : (commanderTitle(sessions, effectiveCommander) ?? effectiveCommander.slice(0, 12))),
        h('button', {
          key: 'start',
          type: 'button',
          className: 'fleet-start',
          'data-state': injectionView.state,
          disabled: injectionView.state === 'sending',
          title: effectiveCommander === undefined
            ? '点左栏任意会话上的「主」指定主对话后，再启动指挥台'
            : injectionView.title,
          onClick: startCommander,
        }, injectionView.label),
        commanderHint && effectiveCommander === undefined
          ? h('span', { key: 'hint', className: 'fleet-start-msg', 'data-kind': 'error' }, '需先点左栏「主」指定主对话')
          : null,
        injectionView.state === 'error' && injectionView.message !== ''
          ? h('span', { key: 'err', className: 'fleet-start-msg', 'data-kind': 'error', title: injectionView.message }, '注入失败')
          : null,
      ]),
      h('div', { key: 'native', className: 'fleet-native' }, h(SlotBoundary, { fallback }, center)),
    ]),
    rightOpen ? resizeHandle('right') : null,
    rightOpen
      ? h('aside', { key: 'right', className: 'fleet-col fleet-right' }, [
        h('div', { key: 'head', className: 'fleet-right-head' }, [
          h('div', { key: 'tabs', className: 'fleet-right-tabs' }, [
            h('button', {
              key: 'd', type: 'button', className: 'fleet-filter',
              'data-on': rightTab === 'detail' ? 'true' : 'false',
              onClick: () => { setRightTab('detail'); persistRightTab('detail'); setDetailOpen(true) },
            }, '详情'),
            h('button', {
              key: 'n', type: 'button', className: 'fleet-filter',
              'data-on': rightTab === 'novel' ? 'true' : 'false',
              onClick: () => { setRightTab('novel'); persistRightTab('novel'); setDetailOpen(true) },
            }, '小说'),
          ]),
          rightTab === 'detail'
            ? h('span', { key: 'dot', className: 'fleet-dot', 'data-state': selectedState })
            : null,
          rightTab === 'detail'
            ? h('span', { key: 'title', className: 'fleet-right-title', title: selected ?? '' }, selectedTitle)
            : h('span', { key: 'title', className: 'fleet-right-title' }, '小说阅读'),
          h('button', { key: 'close', type: 'button', className: 'fleet-close', title: '收起', onClick: closeDetail }, '\u00D7'),
        ]),
        rightTab === 'detail'
          ? h('div', { key: 'meta', className: 'fleet-right-meta', title: selectedSession?.cwd ?? '' },
            (selectedSession?.cwd ?? '') + (selected === undefined ? '' : ' · ' + selected))
          : null,
        h('div', { key: 'body', className: 'fleet-right-body' },
          rightTab === 'novel' ? h(NovelPane) : renderDetail()),
      ])
      : null,
    preview !== null ? h(PreviewDrawer, { key: 'preview', preview, onClose: () => { closeFleetPreview(); setPreview(null) } }) : null,
  ])
}

/** 右侧栏小说阅读：从宿主 /novel-reader/data 拉取 .nvl（记录用 \u0001 分隔，首行为章节名）。 */
function NovelPane(): any {
  const PAGE_CHARS = 900
  const [book, setBook] = React.useState({ loading: true, error: '', chapters: [] as Array<{ t: string; p: string[] }> })
  const [mode, setMode] = React.useState('body') as ['body' | 'toc', (next: 'body' | 'toc') => void]
  const [filter, setFilter] = React.useState('') as [string, (next: string) => void]
  const [tocPage, setTocPage] = React.useState(0) as [number, (next: number) => void]
  const [bodyPage, setBodyPage] = React.useState(0) as [number, (next: number) => void]
  const [idx, setIdx] = React.useState(() => {
    try { const v = Number(localStorage.getItem('fleet.novel.idx') || '0'); return Number.isFinite(v) ? v : 0 } catch { return 0 }
  })
  React.useEffect(() => {
    let cancelled = false
    fetch('/novel-reader/data')
      .then((r) => (r.ok ? r.text() : Promise.reject(new Error('HTTP ' + String(r.status)))))
      .then((text) => {
        if (cancelled) return
        const chapters = text.split('\u0001').filter((rec) => rec.trim() !== '').map((rec) => {
          const clean = rec.replace(/^\n+/, '')
          const nl = clean.indexOf('\n')
          const rawTitle = (nl < 0 ? clean : clean.slice(0, nl)).trim()
          const t = rawTitle.replace(/^\s*\d+\s*[\t ]+/, '').trim() || rawTitle
          const body = nl < 0 ? '' : clean.slice(nl + 1).replace(/\n+$/, '')
          return { t, p: body.split('\n').filter((x) => x.trim() !== '') }
        })
        setBook({ loading: false, error: '', chapters })
      })
      .catch((e) => { if (!cancelled) setBook({ loading: false, error: String((e && e.message) || e), chapters: [] }) })
    return () => { cancelled = true }
  }, [])
  const total = book.chapters.length
  const cur = total > 0 ? Math.min(Math.max(idx, 0), total - 1) : 0
  const chapter = total > 0 ? book.chapters[cur] : { t: '', p: [] as string[] }
  // 正文按字数切屏：不依赖滚动，长章节也能一屏屏读
  const screens: string[][] = []
  {
    let buf: string[] = []
    let size = 0
    for (const para of chapter.p) {
      if (size > 0 && size + para.length > PAGE_CHARS) { screens.push(buf); buf = []; size = 0 }
      buf.push(para)
      size += para.length
    }
    if (buf.length > 0) screens.push(buf)
  }
  const screensTotal = Math.max(1, screens.length)
  const screen = Math.min(bodyPage, screensTotal - 1)
  const goChapter = (next: number): void => {
    const clamped = Math.min(Math.max(next, 0), Math.max(total - 1, 0))
    setIdx(clamped)
    setBodyPage(0)
    try { localStorage.setItem('fleet.novel.idx', String(clamped)) } catch { /* private mode */ }
  }
  // 页内翻页：到本章边界就停住（不自动跨章），跨章只能点「上章 / 下章」
  const step = (dir: number): void => {
    const next = screen + dir
    if (next < 0 || next >= screensTotal) return
    setBodyPage(next)
  }
  // 滚轮节流：触控板一次滑动会连发几十个 wheel 事件，必须合并成一次翻页
  // 滚轮：一次滑动 = 一次翻页。翻页后进入冷却期，冷却期内的所有 wheel 一律丢弃，
  // 否则触控板一次滑动（几十个事件）会连翻几十页。
  const wheelRef = React.useRef({ blockedUntil: 0, acc: 0 })
  const onWheel = (e: any): void => {
    const dy = Number(e?.deltaY || 0)
    if (dy === 0) return
    e.preventDefault?.()
    const w = wheelRef.current
    const now = Date.now()
    if (now < w.blockedUntil) return
    w.acc += dy
    if (Math.abs(w.acc) < 120) return
    const dir = w.acc > 0 ? 1 : -1
    w.acc = 0
    w.blockedUntil = now + 650
    step(dir)
  }
  React.useEffect(() => {
    const onKey = (e: any): void => {
      if (mode !== 'body') return
      const tag = String((e?.target && e.target.tagName) || '').toLowerCase()
      if (tag === 'input' || tag === 'textarea') return
      const key = String(e?.key || '')
      if (key === 'ArrowLeft' || key === 'PageUp') { step(-1); e.preventDefault?.() }
      else if (key === 'ArrowRight' || key === 'PageDown') { step(1); e.preventDefault?.() }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [mode, cur, screen, screensTotal, total])
  if (book.loading) return h('div', { className: 'fleet-warn' }, '正在读取小说…')
  if (book.error !== '') return h('div', { className: 'fleet-warn' }, '读取失败：' + book.error)
  if (total === 0) return h('div', { className: 'fleet-warn' }, '没有可显示的章节')
  const keyword = filter.trim().toLowerCase()
  const listed = book.chapters.map((c, i) => ({ i, t: c.t }))
    .filter((x) => keyword === '' || x.t.toLowerCase().indexOf(keyword) >= 0)
  const head = h('div', { key: 'nav', className: 'fleet-novel-nav' }, [
    h('button', {
      key: 'toc', type: 'button', className: 'fleet-filter',
      'data-on': mode === 'toc' ? 'true' : 'false',
      onClick: () => setMode(mode === 'toc' ? 'body' : 'toc'),
    }, '目录'),
    mode === 'body'
      ? h('button', { key: 'prev', type: 'button', className: 'fleet-filter', title: '上一页 / 上一章（←）', onClick: () => step(-1) }, '‹ 上页')
      : null,
    h('span', { key: 'pos', className: 'fleet-novel-pos' },
      mode === 'toc'
        ? String(cur + 1) + '/' + String(total)
        : String(cur + 1) + '/' + String(total) + ' · ' + String(screen + 1) + '/' + String(screensTotal)),
    mode === 'body'
      ? h('button', { key: 'next', type: 'button', className: 'fleet-filter', title: '下一页（→）', onClick: () => step(1) }, '下页 ›')
      : null,
    mode === 'body'
      ? h('button', { key: 'prevch', type: 'button', className: 'fleet-filter', title: '上一章', onClick: () => goChapter(cur - 1) }, '上章')
      : null,
    mode === 'body'
      ? h('button', { key: 'nextch', type: 'button', className: 'fleet-filter', title: '下一章', onClick: () => goChapter(cur + 1) }, '下章')
      : null,
  ])
  if (mode === 'toc') {
    const PAGE = 80
    const pages = Math.max(1, Math.ceil(listed.length / PAGE))
    const page = Math.min(tocPage, pages - 1)
    const slice = listed.slice(page * PAGE, page * PAGE + PAGE)
    return h('div', { className: 'fleet-novel' }, [
      head,
      h('input', {
        key: 'filter', className: 'fleet-novel-filter', type: 'search',
        placeholder: '筛选章节（如 破庙 / 第12章）', value: filter,
        onInput: (e: any) => { setFilter(String(e?.target?.value ?? '')); setTocPage(0) },
      }),
      h('div', { key: 'pager', className: 'fleet-novel-nav' }, [
        h('button', { key: 'pp', type: 'button', className: 'fleet-filter', onClick: () => setTocPage(Math.max(0, page - 1)) }, '‹ 页'),
        h('span', { key: 'pi', className: 'fleet-novel-pos' }, '第 ' + String(page + 1) + '/' + String(pages) + ' 页 · 共 ' + String(listed.length) + ' 章'),
        h('button', { key: 'pn', type: 'button', className: 'fleet-filter', onClick: () => setTocPage(Math.min(pages - 1, page + 1)) }, '页 ›'),
      ]),
      h('div', { key: 'list', className: 'fleet-novel-list' },
        slice.length === 0
          ? [h('div', { key: 'empty', className: 'fleet-warn' }, '没有匹配的章节')]
          : slice.map((x) => h('button', {
            key: 'c' + String(x.i), type: 'button', className: 'fleet-novel-item',
            'data-on': x.i === cur ? 'true' : 'false',
            title: x.t,
            onClick: () => { goChapter(x.i); setMode('body') },
          }, String(x.i + 1) + '. ' + x.t))),
    ])
  }
  return h('div', { className: 'fleet-novel' }, [
    head,
    h('div', { key: 't', className: 'fleet-novel-title' }, chapter.t),
    h('div', {
      key: 'c', className: 'fleet-novel-body',
      onWheel: onWheel,
    }, (screens[screen] || []).map((line, i) => h('p', { key: i }, line))),
  ])
}
function apply(ctx: ClientContext): void {
  ctxRef.current = ctx
  // File links inside the Fleet panel open in Fleet's own preview drawer: the
  // host right-sidebar preview has no session surface while a main panel is
  // active (see the fallback notes above), so calling it would only throw.
  // On a layout that does mount a surface for the clicked session the click is
  // left to the host untouched (native preview, no behavior change).
  ctx.effect(() => installFileLinkFallback(() => sidebarRightService(ctxRef.current)), 'dsh-fleet: file-link fallback')
  try {
    ctx.slots.inject('main', () => ctx.slots.register({
      name: 'main',
      key: PANEL_KEY,
      // Declaring the detail seat is what makes the framework inject
      // `renderSlot` + `SessionProvider` into the panel occupant (structure B'').
      children: { 'fleet.detail': { kind: 'single', scope: 'session' } },
    }, FleetPanel))
    ctx.slots.inject('sidebar.panellist', () => ctx.slots.register({
      name: 'sidebar.panellist',
      id: ROW_ID,
      order: 30,
      label: () => 'Fleet',
    }, (owner: { size?: number } = {}) => h('span', {
      style: { fontSize: owner.size ?? 16, lineHeight: 1, display: 'inline-block' },
      'aria-hidden': 'true',
    }, '\u2691')))
  } catch (error) {
    console.error('[dsh-fleet] registration failed:', error)
  }
}

exports.name = PLUGIN_NAME
exports.inject = inject
exports.apply = apply
// Pure decision helpers, exported for the node:test suite only.
exports.__internals = {
  isActivationKey,
  resolveInjectionView,
  shouldBindCenter,
  focusSession,
  isSessionMissing,
  isRetryableInjectionFailure,
  injectionFailureMessage,
  taskStatusLabel,
  normalizeTasks,
  filterTasks,
  isTaskArchived,
  isTerminalStatus,
  taskExecutor,
  taskException,
  evidenceItems,
  evidenceCount,
  notePreview,
  sourceLabel,
  TaskList,
  groupTasks,
  taskGroupOf,
  isTaskStale,
  taskSortKey,
  relativeActivity,
  objectItems,
  DEFAULT_ARCHIVE_HOURS,
  sessionIdKey,
  planTaskOpen,
  optionalService,
  containRender,
  SlotBoundary,
  openFleetPreview,
  closeFleetPreview,
  hasSidebarSurface,
  sidebarRightService,
  fileLinkClick,
  installFileLinkFallback,
  clickFilePath,
  clickSessionId,
  decodeReferenceLabel,
  looksLikeFilePath,
  joinFilePath,
  fileDirname,
  renderMarkdown,
  inlineMarkdown,
  safeHref,
}
