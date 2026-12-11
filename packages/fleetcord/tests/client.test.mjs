import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const packageRoot = dirname(dirname(fileURLToPath(import.meta.url)))
const bundle = readFileSync(join(packageRoot, 'client', 'client.js'), 'utf8')

/** Evaluate the built lazy-CJS client bundle against a minimal browser stub. */
function loadClient() {
  let exports
  const ReactStub = {
    createElement: (type, props, ...children) => ({ type, props: props ?? {}, children }),
    Component: class {
      constructor(props) { this.props = props; this.state = {} }
    },
    useState: (initial) => [initial, () => {}],
    useEffect: () => {},
    useCallback: (callback) => callback,
    useSyncExternalStore: (_subscribe, getSnapshot) => getSnapshot(),
    useRef: (initial) => ({ current: initial }),
  }
  const requireStub = (id) => {
    if (id === 'react') return ReactStub
    throw new Error('unexpected require: ' + id)
  }
  const browserWindow = {
    __ModuleLoader__: { load: ({ id, factory }) => { exports = factory(requireStub); exports.__id = id } },
    localStorage: { getItem: () => null, setItem: () => {} },
    setTimeout: (callback) => { callback(); return 0 },
  }
  const documentStub = {
    getElementById: () => null,
    createElement: () => ({ id: '', style: {}, textContent: '' }),
    head: { appendChild: () => {} },
  }
  // The bundle is a plain script: window/document are the only globals it reads.
  new Function('window', 'document', 'localStorage', bundle)(browserWindow, documentStub, browserWindow.localStorage)
  return exports
}

const client = loadClient()

test('client bundle exports the plugin entry points', () => {
  assert.equal(client.__id, 'fleetcord')
  assert.equal(client.name, 'fleetcord')
  assert.deepEqual(client.inject, ['slots', 'layout', 'sessions'])
  assert.equal(typeof client.apply, 'function')
  assert.equal(typeof client.__internals, 'object')
})

test('apply registers the main panel with its detail seat and the sidebar entry', () => {
  const registrations = []
  const ctx = {
    slots: {
      inject: (_slot, callback) => callback(),
      register: (options, component) => {
        registrations.push({ options, component })
        return () => {}
      },
    },
    layout: { selectPanel: () => {} },
    sessions: { open: () => {} },
    get: () => undefined,
    effect: () => {},
  }
  client.apply(ctx)
  assert.equal(registrations.length, 2)
  const [main, sidebar] = registrations
  assert.equal(main.options.name, 'main')
  assert.equal(main.options.key, 'fleet')
  assert.equal(main.options.children['fleet.detail'].kind, 'single')
  assert.equal(main.options.children['fleet.detail'].scope, 'session')
  assert.equal(sidebar.options.name, 'sidebar.panellist')
  assert.equal(sidebar.options.id, 'fleet')
  assert.equal(sidebar.options.order, 30)
  assert.equal(sidebar.options.label(), 'Fleet')
})

test('isActivationKey ignores keydown bubbling from the pin button', () => {
  const { isActivationKey } = client.__internals
  const card = { kind: 'card' }
  const pin = { kind: 'pin' }
  assert.equal(isActivationKey({ key: 'Enter', target: card, currentTarget: card }), true)
  assert.equal(isActivationKey({ key: ' ', target: card, currentTarget: card }), true)
  assert.equal(isActivationKey({ key: 'Enter', target: pin, currentTarget: card }), false)
  assert.equal(isActivationKey({ key: ' ', target: pin, currentTarget: card }), false)
  assert.equal(isActivationKey({ key: 'a', target: card, currentTarget: card }), false)
  assert.equal(isActivationKey({ key: 'Tab', target: card, currentTarget: card }), false)
})

test('resolveInjectionView never reports a stale 「已注入」 for another commander', () => {
  const { resolveInjectionView } = client.__internals
  // A succeeded injection for A must not leak into the button when the pinned
  // commander has switched to B (the state bug review flagged).
  assert.equal(resolveInjectionView({ targetId: 'a', state: 'ok', message: '' }, 'b', false).state, 'idle')
  assert.equal(resolveInjectionView({ targetId: 'a', state: 'ok', message: '' }, 'b', false).label, '启动指挥台')
  // Same session: the recorded success survives and reads as 已注入.
  assert.equal(resolveInjectionView({ targetId: 'a', state: 'ok', message: '' }, 'a', false).state, 'ok')
  assert.equal(resolveInjectionView({ targetId: 'a', state: 'ok', message: '' }, 'a', false).label, '已注入 ✓')
  // Server-side record alone (no click this mount) also reads as 已注入.
  const recorded = resolveInjectionView({ state: 'idle', message: '' }, 'a', true)
  assert.equal(recorded.state, 'ok')
  assert.equal(recorded.label, '已注入 ✓')
  // Sending state is shown only for the active target.
  assert.equal(resolveInjectionView({ targetId: 'a', state: 'sending', message: '' }, 'a', false).label, '注入中…')
  assert.equal(resolveInjectionView({ targetId: 'a', state: 'sending', message: '' }, 'b', false).label, '启动指挥台')
  // Errors only show for the session they happened in.
  assert.equal(resolveInjectionView({ targetId: 'a', state: 'error', message: 'boom' }, 'a', false).message, 'boom')
  assert.equal(resolveInjectionView({ targetId: 'a', state: 'error', message: 'boom' }, 'b', false).message, '')
})

test('shouldBindCenter requires a commander plus the host binding capabilities', () => {
  const { shouldBindCenter } = client.__internals
  assert.equal(shouldBindCenter('session-a', true, true), true)
  assert.equal(shouldBindCenter(undefined, true, true), false)
  assert.equal(shouldBindCenter('', true, true), false)
  assert.equal(shouldBindCenter('session-a', false, true), false)
  assert.equal(shouldBindCenter('session-a', true, false), false)
})

test('session ids match across the session-<uuid> and bare <uuid> spellings', () => {
  assert.equal(client.__internals.sessionIdKey('session-abc'), 'abc')
  assert.equal(client.__internals.sessionIdKey('abc'), 'abc')
  assert.equal(client.__internals.isSessionMissing('session-abc', ['abc']), false)
  assert.equal(client.__internals.isSessionMissing('session-abc', ['other']), true)
})

test('a late preview response does not reopen a closed drawer', async () => {
  const original = globalThis.fetch
  let release
  globalThis.fetch = () => new Promise((resolve) => { release = resolve })
  try {
    const shown = []
    client.__internals.openFleetPreview('/srv/work/a.md', (preview) => shown.push(preview))
    client.__internals.closeFleetPreview()
    release({ ok: true, text: async () => 'late body' })
    await new Promise((resolve) => setTimeout(resolve, 0))
    assert.equal(shown.some((preview) => preview.kind === 'text'), false,
      'a response that lands after close must not replace the drawer')
  } finally {
    globalThis.fetch = original
  }
})

test('isSessionMissing treats an empty snapshot as loading, not deleted', () => {
  const { isSessionMissing } = client.__internals
  assert.equal(isSessionMissing('session-a', []), false)
  assert.equal(isSessionMissing('session-a', ['session-a', 'session-b']), false)
  assert.equal(isSessionMissing('session-a', ['session-b']), true)
  assert.equal(isSessionMissing(undefined, ['session-a']), false)
  assert.equal(isSessionMissing('', ['session-a']), false)
})

test('injection failures distinguish warm-up retries from real errors', () => {
  const { isRetryableInjectionFailure, injectionFailureMessage } = client.__internals
  assert.equal(isRetryableInjectionFailure(409, 'no live agent for this session (open the conversation first)'), true)
  assert.equal(isRetryableInjectionFailure(409, 'message "x" is already pending'), true)
  assert.equal(isRetryableInjectionFailure(409, 'queue rejected'), false)
  assert.equal(isRetryableInjectionFailure(500, 'no live agent'), false)
  assert.match(injectionFailureMessage(409, 'no live agent for this session'), /没有活动 agent/)
  assert.equal(injectionFailureMessage(409, 'queue rejected'), 'queue rejected')
  assert.equal(injectionFailureMessage(500, 'internal error'), 'internal error')
})

test('task table helpers label statuses and validate wire data', () => {
  const { taskStatusLabel, normalizeTasks } = client.__internals
  assert.equal(taskStatusLabel('passed'), '已通过')
  assert.equal(taskStatusLabel('rework'), '返工')
  assert.equal(taskStatusLabel('needs_decision'), '待拍板')
  assert.equal(taskStatusLabel('unknown-state'), '未知')
  const tasks = normalizeTasks([
    { id: 'T01', title: '修登录', status: 'passed', round: 2, workerSessionId: 's1', reporterSessionId: 's0', workspace: 'D:/w', acceptance: { passed: 2, failed: 0 } },
    { id: '', title: '缺 id', status: 'running' },
    { title: '缺 id 字段', status: 'running' },
    'not-an-object',
    { id: 'T02', title: '缺状态' },
  ])
  assert.equal(tasks.length, 1)
  assert.deepEqual(tasks[0].acceptance, { passed: 2, failed: 0 })
  assert.equal(tasks[0].round, 2)
  assert.equal(tasks[0].reporterSessionId, 's0')
  assert.equal(normalizeTasks(undefined).length, 0)
  // acceptance with non-number members is dropped, not guessed.
  const [noAcceptance] = normalizeTasks([{ id: 'T03', title: 'x', status: 'running', acceptance: { passed: '2', failed: 0 } }])
  assert.equal(noAcceptance.acceptance, undefined)
})

test('markdown preview refuses executable URL schemes', () => {
  const { safeHref, inlineMarkdown } = client.__internals
  assert.equal(safeHref('https://example.com/a.md'), 'https://example.com/a.md')
  assert.equal(safeHref('mailto:ops@example.com'), 'mailto:ops@example.com')
  assert.equal(safeHref('D:/docs/a.md'), 'D:/docs/a.md')
  assert.equal(safeHref('javascript:alert%281%29.md'), '')
  assert.equal(safeHref('data:text/html,<b>x</b>.md'), '')
  assert.equal(safeHref('vbscript:msgbox(1).md'), '')
  const html = inlineMarkdown('[x](javascript:alert%281%29.md)')
  assert.ok(!html.includes('href="javascript'), html)
})

test('groupTasks keeps a terminal card in doneToday until the archive window', () => {
  const { groupTasks } = client.__internals
  const now = new Date()
  const hoursAgo = (hours) => new Date(now.getTime() - hours * 3600000).toISOString()
  const groups = groupTasks([
    { id: 'Y1', title: '昨晚完成', status: 'passed', updatedAt: hoursAgo(13) },
    { id: 'Y2', title: '超过窗口', status: 'passed', updatedAt: hoursAgo(25) },
    { id: 'Y3', title: '显式归档', status: 'passed', updatedAt: hoursAgo(13), archivedAt: hoursAgo(1) },
    { id: 'Y4', title: '刚失败', status: 'failed', updatedAt: hoursAgo(2) },
  ], { now, archiveHours: 24 })
  const byKey = Object.fromEntries(groups.map((group) => [group.key, group.tasks.map((task) => task.id)]))
  assert.deepEqual(byKey.doneToday, ['Y4', 'Y1'])
  assert.deepEqual(byKey.archived, ['Y3', 'Y2'])
})

test('normalizeTasks preserves fleetd report fields and unknown extras', () => {
  const { normalizeTasks } = client.__internals
  const [task] = normalizeTasks([{
    id: 'T20',
    title: 'T20 保留字段',
    status: 'running',
    workerSessionId: 'session-w',
    source: 'fleetd-report',
    reportedAt: '2026-11-28T01:02:03.000Z',
    note: '等待复核',
    evidence: ['log://t20/1', { kind: 'sha', value: 'abc123' }],
    futureField: { nested: [1, 2, 3] },
    acceptance: { passed: 2, failed: 1 },
  }])
  assert.equal(task.source, 'fleetd-report')
  assert.equal(task.reportedAt, '2026-11-28T01:02:03.000Z')
  assert.equal(task.note, '等待复核')
  assert.deepEqual(task.evidence, ['log://t20/1', { kind: 'sha', value: 'abc123' }])
  assert.deepEqual(task.futureField, { nested: [1, 2, 3] })
  assert.deepEqual(task.acceptance, { passed: 2, failed: 1 })
  // A normalized copy must round-trip without losing the extras.
  const [again] = normalizeTasks([JSON.parse(JSON.stringify(task))])
  assert.deepEqual(again, task)
})

test('filterTasks buckets task statuses for the left column', () => {
  const { filterTasks } = client.__internals
  const tasks = [
    { id: 'T1', status: 'running' },
    { id: 'T2', status: 'rework' },
    { id: 'T3', status: 'needs_decision' },
    { id: 'T4', status: 'passed' },
    { id: 'T5', status: 'failed' },
    { id: 'T6', status: 'queued' },
  ]
  assert.deepEqual(filterTasks(tasks, 'active').map((task) => task.id), ['T1', 'T2', 'T6'])
  assert.deepEqual(filterTasks(tasks, 'decision').map((task) => task.id), ['T3'])
  assert.deepEqual(filterTasks(tasks, 'done').map((task) => task.id), ['T4', 'T5'])
  assert.equal(filterTasks(tasks, 'all').length, 6)
  assert.equal(filterTasks([], 'active').length, 0)
})

test('focusSession re-enters the panel only when asked', () => {
  const calls = []
  const ctx = {
    slots: { inject: (_slot, callback) => callback(), register: () => () => {} },
    layout: { selectPanel: (id) => calls.push('panel:' + id) },
    sessions: { open: (id) => calls.push('open:' + id) },
    get: () => ({ openSession: (id) => calls.push('workspace:' + id) }),
    effect: () => {},
  }
  client.apply(ctx)
  const { focusSession } = client.__internals
  focusSession('session-a')
  assert.deepEqual(calls, ['workspace:session-a', 'panel:fleet'])
  calls.length = 0
  // Fallback buttons must stay on the native page: no bounce back to Fleet.
  focusSession('session-b', { reenter: false })
  assert.deepEqual(calls, ['workspace:session-b'])
})

// T350: reading moved out to the standalone @local/novel-reader plugin. Fleet
// keeps one entry button and must not ship a pane, pagination or wheel paging.
test('Fleet ships no novel pane or wheel paging and only delegates the entry', () => {
  const { CLIENT_BUILD_TAG, FLEET_CSS, openNovelReader } = client.__internals
  assert.ok(Number(CLIENT_BUILD_TAG.slice(1)) >= 1248, 'build tag must bump for T351')
  assert.doesNotMatch(FLEET_CSS, /\.fleet-novel/)
  assert.doesNotMatch(bundle, /NovelPane|wheelSteps|blockedUntil/)
  assert.equal(typeof openNovelReader, 'function')
})

test('openNovelReader opens the reader tab directly when the host has a surface', async () => {
  const { openNovelReader } = client.__internals
  const opened = []
  const result = await openNovelReader({
    get: () => ({
      openTab: (kind) => { opened.push(kind) },
      mounted: { getSnapshot: () => 'session-a' },
    }),
  })
  assert.equal(result.opened, true)
  assert.deepEqual(opened, ['novelReader'])
  assert.match(result.message, /已在右侧栏打开「阅读」/)
})

test('openNovelReader hands the main panel back to the Conversation when Fleet owns it', async () => {
  const { openNovelReader, mountedSidebarSession } = client.__internals
  let surface
  let selectedPanel
  const listeners = new Set()
  const opened = []
  const sidebarRight = {
    // The real host throws exactly this while a global panel is selected.
    openTab: (kind) => {
      if (surface === undefined) throw new Error('sidebarRight: no session surface is mounted')
      opened.push(kind)
    },
    mounted: {
      getSnapshot: () => surface,
      subscribe: (listener) => { listeners.add(listener); return () => listeners.delete(listener) },
    },
  }
  assert.equal(mountedSidebarSession(sidebarRight), '')
  const result = await openNovelReader({
    get: (name) => (name === 'sidebarRight' ? sidebarRight : undefined),
    layout: {
      selectPanel: (id) => {
        selectedPanel = id
        surface = 'session-a'
        for (const listener of [...listeners]) listener()
      },
    },
  }, { timeoutMs: 50 })
  assert.equal(selectedPanel, null, 'selectPanel(null) selects the Conversation')
  assert.equal(mountedSidebarSession(sidebarRight), 'session-a')
  assert.deepEqual(opened, ['novelReader'])
  assert.equal(result.opened, true)
  assert.match(result.message, /切回对话/)
})

test('openNovelReader retries while the host commits the seat store', async () => {
  const { openNovelReader } = client.__internals
  let surface
  let refusals = 2
  const opened = []
  const sidebarRight = {
    // The `mounted` value arrives before the seat's adopted store does, so the
    // first post-switch attempt can still be refused by the host.
    openTab: (kind) => {
      if (surface === undefined || refusals > 0) {
        refusals -= 1
        throw new Error('sidebarRight: no session surface is mounted')
      }
      opened.push(kind)
    },
    mounted: { getSnapshot: () => surface, subscribe: () => () => {} },
  }
  const result = await openNovelReader({
    get: (name) => (name === 'sidebarRight' ? sidebarRight : undefined),
    layout: { selectPanel: () => { surface = 'session-a' } },
  }, { timeoutMs: 500 })
  assert.equal(result.opened, true)
  assert.deepEqual(opened, ['novelReader'])
})

test('openNovelReader reports precisely when it cannot open', async () => {
  const { openNovelReader } = client.__internals
  // No sidebar service at all: the reader plugin is not in this profile runtime.
  const missing = await openNovelReader(undefined)
  assert.equal(missing.opened, false)
  assert.match(missing.message, /阅读器插件未就绪/)
  // The service exists but the reader's client half never registered its kind.
  const noKind = await openNovelReader({
    get: () => ({ openTab: () => { throw new Error('sidebarRight: no tab type is registered as "novelReader"') } }),
  })
  assert.equal(noKind.opened, false)
  assert.match(noKind.message, /阅读器客户端未加载/)
  // A surface-less host without a layout service cannot hand the screen back.
  const noLayout = await openNovelReader({
    get: () => ({ openTab: () => { throw new Error('sidebarRight: no session surface is mounted') } }),
  })
  assert.equal(noLayout.opened, false)
  assert.match(noLayout.message, /没有会话基面/)
  // The Conversation never mints a surface: the click must not claim success.
  const timedOut = await openNovelReader({
    get: (name) => (name === 'sidebarRight' ? {
      openTab: () => { throw new Error('sidebarRight: no session surface is mounted') },
      mounted: { getSnapshot: () => undefined, subscribe: () => () => {} },
    } : undefined),
    layout: { selectPanel: () => {} },
  }, { timeoutMs: 10 })
  assert.equal(timedOut.opened, false)
  assert.match(timedOut.message, /还没渲染右栏/)
})
