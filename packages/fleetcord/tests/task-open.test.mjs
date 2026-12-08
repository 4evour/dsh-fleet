import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const packageRoot = dirname(dirname(fileURLToPath(import.meta.url)))
const bundle = readFileSync(join(packageRoot, 'client', 'client.js'), 'utf8')

/**
 * Evaluate the built lazy-CJS client bundle against a minimal browser stub and
 * hand back the module exports plus the captured window listeners, so a click can
 * be dispatched through the bundle's own capture handler.
 */
function loadClient() {
  let exports
  const listeners = []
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
    addEventListener: (type, handler, capture) => listeners.push({ type, handler, capture }),
    removeEventListener: (type, handler) => {
      const index = listeners.findIndex((row) => row.type === type && row.handler === handler)
      if (index >= 0) listeners.splice(index, 1)
    },
  }
  const documentStub = {
    getElementById: () => null,
    createElement: () => ({ id: '', style: {}, textContent: '' }),
    head: { appendChild: () => {} },
    addEventListener: () => {},
    removeEventListener: () => {},
  }
  // The bundle is a plain script: window/document/localStorage are its globals.
  new Function('window', 'document', 'localStorage', bundle)(browserWindow, documentStub, browserWindow.localStorage)
  return { exports, listeners }
}

const { exports: client, listeners } = loadClient()
const internals = client.__internals

/**
 * A context that behaves like the host's Cordis proxy: every service the plugin
 * did not declare in `inject` throws on direct read. This is the exact failure
 * the panel used to hit ("cannot get property \"sidebarRight\" without inject").
 */
function cordisContext(provided = {}) {
  const allowed = new Set(['slots', 'layout', 'sessions', 'effect', 'get', 'inject', 'provide', 'on', 'fiber', 'reflect'])
  const target = { ...provided }
  target.get = (name) => (Object.hasOwn(provided, name) ? provided[name] : undefined)
  target.effect = (callback) => {
    const dispose = typeof callback === 'function' ? callback() : undefined
    return typeof dispose === 'function' ? dispose : () => {}
  }
  return new Proxy(target, {
    get(object, property) {
      if (typeof property === 'symbol' || Object.hasOwn(object, property)) return object[property]
      if (allowed.has(property)) return undefined
      throw new Error('cannot get property "' + property + '" without inject')
    },
  })
}

/** One click target inside the panel, shaped like the DOM nodes the handler sees. */
function fakeTarget({ path = 'not a path', sessionId = 'session-a' } = {}) {
  const sessionSeat = {
    getAttribute: (name) => (name === 'data-conversation-session' ? sessionId : null),
    closest: () => null,
    textContent: '',
    parentElement: null,
  }
  const panelRoot = { textContent: '', parentElement: null, getAttribute: () => null, closest: () => null }
  const anchor = {
    textContent: path,
    parentElement: null,
    getAttribute: (name) => (name === 'href' ? path : null),
    closest: (selector) => (selector === '[data-conversation-session]' ? sessionSeat : null),
  }
  return {
    textContent: path,
    parentElement: null,
    getAttribute: () => null,
    closest(selector) {
      if (selector === '[data-fleet-panel="root"]') return panelRoot
      if (selector === '[data-conversation-session]') return sessionSeat
      if (selector === 'a[href]') return anchor
      if (selector === 'code') return null
      return null
    },
  }
}

test('a task card with a worker binding opens the worker and keeps the reporter as parent', () => {
  const plan = internals.planTaskOpen(
    { workerSessionId: 'session-w', reporterSessionId: 'session-r' },
    [{ id: 'session-r' }, { id: 'session-w' }],
  )
  assert.deepEqual(plan, { sessionId: 'session-w', parentId: 'session-r', via: 'worker' })
})

test('worker priority is unchanged even when the panel does not list the worker', () => {
  // Agent Teams children may only exist in the host catalog; the address is
  // resolved through `subagentAddress`, so an unlisted id is passed through.
  const plan = internals.planTaskOpen(
    { workerSessionId: 'session-child', reporterSessionId: 'session-r' },
    [{ id: 'session-r' }],
  )
  assert.deepEqual(plan, { sessionId: 'session-child', parentId: 'session-r', via: 'worker' })
  // A worker without a recorded reporter must not invent a parent (no '' either).
  const orphan = internals.planTaskOpen({ workerSessionId: 'session-child' }, [])
  assert.deepEqual(orphan, { sessionId: 'session-child', parentId: undefined, via: 'worker' })
  assert.equal(Object.hasOwn(orphan, 'parentId'), true)
})

test('every listed id is opened in the session snapshot spelling', () => {
  // The synthetic all-zero UUID is the repo-sanctioned placeholder for a session id.
  const uuid = '00000000-0000-0000-0000-000000000000'
  const listed = [{ id: 'session-' + uuid }, { id: 'session-parent' }]
  // A listed worker recorded as a bare uuid must reach retain as `session-<uuid>`.
  const worker = internals.planTaskOpen({ workerSessionId: uuid, reporterSessionId: 'session-parent' }, listed)
  assert.deepEqual(worker, { sessionId: 'session-' + uuid, parentId: 'session-parent', via: 'worker' })
  // The parent address follows the same rule.
  const parent = internals.planTaskOpen({ workerSessionId: 'session-child', reporterSessionId: uuid }, listed)
  assert.equal(parent.parentId, 'session-' + uuid)
  // An unlisted parent is still passed through verbatim (subagent address path).
  const unlistedParent = internals.planTaskOpen({ workerSessionId: 'session-child', reporterSessionId: 'gone' }, [])
  assert.equal(unlistedParent.parentId, 'gone')
})

test('a card without a worker falls back to the reporting session', () => {
  const plan = internals.planTaskOpen(
    { workerSessionId: '', reporterSessionId: 'session-r' },
    [{ id: 'session-r' }],
  )
  assert.deepEqual(plan, { sessionId: 'session-r', parentId: undefined, via: 'reporter' })
  // The reporter is a parent, never its own parent: the parent seat stays empty.
  assert.equal(plan.parentId, undefined)
})

test('the reporter fallback resolves the listed spelling of the id', () => {
  const uuid = '00000000-0000-0000-0000-000000000000'
  const plan = internals.planTaskOpen(
    { workerSessionId: '', reporterSessionId: uuid },
    [{ id: 'session-' + uuid }],
  )
  assert.equal(plan.sessionId, 'session-' + uuid)
  assert.equal(plan.via, 'reporter')
})

test('an unlisted reporter is never selected (retain would throw for it)', () => {
  assert.equal(internals.planTaskOpen({ workerSessionId: '', reporterSessionId: 'session-gone' }, [{ id: 'session-x' }]), undefined)
  assert.equal(internals.planTaskOpen({ workerSessionId: '', reporterSessionId: 'session-gone' }, []), undefined)
})

test('a card with neither binding opens nothing', () => {
  assert.equal(internals.planTaskOpen({ workerSessionId: '' }, []), undefined)
  assert.equal(internals.planTaskOpen({ workerSessionId: '', reporterSessionId: '' }, [{ id: 'session-a' }]), undefined)
  assert.equal(internals.planTaskOpen({}, [{ id: 'session-a' }]), undefined)
})

test('the compiled openTask opens exactly what planTaskOpen resolves', () => {
  const start = bundle.indexOf('const openTask = (task) => {')
  assert.notEqual(start, -1, 'compiled openTask present')
  const body = bundle.slice(start, bundle.indexOf('\n    };', start))
  assert.match(body, /planTaskOpen\(task, sessions\)/)
  assert.match(body, /setWorkerParentId\(plan\.parentId\)/)
  assert.match(body, /select\(plan\.sessionId\)/)
  // Neither seat may fall back to an empty string or an unresolved id.
  assert.ok(!/setWorkerParentId\([^)]*''/.test(body), 'no empty-string parent: ' + body)
  assert.ok(!/select\([^)]*\?\? /.test(body), 'no `actual?.id ?? target` selection: ' + body)
  assert.ok(!/workerSessionId === '' \? ''/.test(body), 'v1 empty-string parent removed: ' + body)
})

test('optionalService contains the inject error instead of letting it escape', () => {
  // Direct read of an undeclared service throws in Cordis; the helper returns
  // undefined and the click handler keeps running.
  const throwing = {
    get: () => undefined,
    get sidebarRight() { throw new Error('cannot get property "sidebarRight" without inject') },
  }
  assert.equal(internals.optionalService(throwing, 'sidebarRight'), undefined)
  assert.equal(internals.sidebarRightService(throwing), undefined)
  // No `get` face at all (older host): still undefined, never a throw.
  assert.equal(internals.sidebarRightService({}), undefined)
  assert.equal(internals.sidebarRightService(undefined), undefined)
  // A provided service is returned through the inject-free lookup...
  const face = { screen: () => undefined }
  assert.equal(internals.sidebarRightService({ get: () => face }), face)
  // ...and through the declared property when `get` is unavailable.
  assert.equal(internals.sidebarRightService({ sidebarRight: face }), face)
  // A throwing `get` must not mask the property face.
  const getThrows = {
    get: () => { throw new Error('get failed') },
    sidebarRight: face,
  }
  assert.equal(internals.sidebarRightService(getThrows), face)
})

test('a file click on a context without the sidebarRight service still opens the preview', () => {
  const opened = []
  const authorise = internals.fileLinkClick(fakeTarget({ path: 'D:/repo/docs/report.md' }), {
    readSidebarRight: () => internals.sidebarRightService(cordisContext({})),
    openPreview: (path) => opened.push(path),
  })
  assert.equal(authorise, true)
  assert.deepEqual(opened, ['D:/repo/docs/report.md'])
})

test('the window capture handler never throws for a non-injected service', () => {
  const strict = cordisContext({})
  const previews = []
  const dispose = internals.installFileLinkFallback(
    () => internals.sidebarRightService(strict),
    () => (path) => previews.push(path),
  )
  const entry = listeners.filter((row) => row.type === 'click').at(-1)
  assert.ok(entry !== undefined, 'handler installed')
  assert.equal(entry.capture, true, 'capture phase: runs before the host listener')
  const event = fakeTarget({ path: 'D:/repo/docs/report.md' })
  const dom = { target: event, defaultPrevented: false, preventDefault() { this.defaultPrevented = true }, stopPropagation() {} }
  assert.doesNotThrow(() => entry.handler(dom))
  assert.deepEqual(previews, ['D:/repo/docs/report.md'])
  assert.equal(dom.defaultPrevented, true, 'the fallback owns the click')
  dispose()
})

test('apply() touches no service outside the declared inject list', () => {
  const registrations = []
  const ctx = cordisContext({
    slots: {
      inject: (_slot, callback) => callback(),
      register: (options, component) => { registrations.push({ options, component }); return () => {} },
    },
    layout: { selectPanel: () => {} },
    sessions: { open: () => {} },
  })
  assert.doesNotThrow(() => client.apply(ctx))
  assert.equal(registrations.length, 2)
})

test('focusSession reads the workspace service through the guarded face', () => {
  const calls = []
  const ctx = cordisContext({
    slots: { inject: (_slot, callback) => callback(), register: () => () => {} },
    layout: { selectPanel: (id) => calls.push('panel:' + id) },
    sessions: { open: (id) => calls.push('open:' + id) },
  })
  client.apply(ctx)
  // uiWorkspace is not in `inject`, so the strict context throws on a direct read.
  assert.doesNotThrow(() => internals.focusSession('session-a', { reenter: false }))
  assert.deepEqual(calls, ['open:session-a'])
})

/** Flatten the text of a stubbed React element tree. */
function textOf(node) {
  if (node === null || node === undefined || node === false) return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(textOf).join('')
  return textOf(node.children)
}

test('containRender turns a thrown render into one visible line', () => {
  const rendered = internals.containRender('右栏渲染失败', () => { throw new Error('boom') })
  const text = textOf(rendered)
  assert.match(text, /右栏渲染失败/)
  assert.match(text, /boom/)
  // A render that works is passed through untouched.
  const ok = internals.containRender('右栏渲染失败', () => 'fine')
  assert.equal(ok, 'fine')
})

test('the compiled renderDetail cannot throw into the panel root', () => {
  assert.match(bundle, /const renderDetail = \(\) => containRender\(/)
  // The right column must not mount a second conversation for the session the
  // center already shows: that is the duplicate-composer case.
  const bodyStart = bundle.indexOf('const detailBody = () => {')
  assert.notEqual(bodyStart, -1)
  const guard = bundle.indexOf('if (rightPaneIsCommander) {', bodyStart)
  const provider = bundle.indexOf('return h(props.SessionProvider, { session: workerRef }', bodyStart)
  assert.ok(guard > bodyStart, 'same-session guard present')
  assert.ok(provider > guard, 'guard runs before the embedded conversation is mounted')
  // containRender only sees element construction; a descendant that throws while
  // React renders it must land on the panel's own error boundary instead.
  assert.match(
    bundle.slice(provider, provider + 200),
    /h\(SlotBoundary, \{ fallback: detailBoundaryFallback \}/,
    'the embedded conversation sits inside the panel error boundary',
  )
})

test('the panel error boundary swaps in its fallback after a descendant throws', () => {
  const Boundary = internals.SlotBoundary
  assert.equal(typeof Boundary, 'function')
  const child = { type: 'conversation', props: {}, children: [] }
  const fallback = { type: 'div', props: { className: 'fleet-warn' }, children: ['渲染失败'] }
  // Before any error React renders the children untouched.
  const instance = new Boundary({ children: child, fallback })
  assert.equal(instance.render(), child)
  // `getDerivedStateFromError` is the contract React uses for the fallback swap.
  const derived = Boundary.getDerivedStateFromError(new Error('boom'))
  assert.deepEqual(Object.keys(derived), ['error'])
  assert.match(String(derived.error.message), /boom/)
  instance.state = { ...instance.state, ...derived }
  assert.equal(instance.render(), fallback)
})
