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
const { hasSidebarSurface, fileLinkClick, clickFilePath, decodeReferenceLabel, looksLikeFilePath, renderMarkdown, openFleetPreview, joinFilePath, fileDirname, installFileLinkFallback } = client.__internals

/** One inline `<code>` element with the given visible label. */
function inlineCode(label) {
  return {
    tagName: 'CODE',
    textContent: label,
    parentElement: { closest: () => null },
    getAttribute: () => null,
    closest: () => null,
  }
}

/** One click target with a link/chip element and an optional session seat. */
function fakeTarget({ path, sessionId = 'session-a', inPanel = true, kind = 'anchor', code = null }) {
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
  const chip = {
    tagName: 'BUTTON',
    textContent: path.split(/[\\/]/).pop(),
    parentElement: null,
    getAttribute: (name) => (name === 'title' ? path : null),
    closest: () => null,
  }
  const card = {
    tagName: 'DIV',
    textContent: 'T01 修复文档预览 → 更新 docs/plan.md',
    parentElement: null,
    getAttribute: () => null,
    closest: () => null,
  }
  const target = {
    textContent: path,
    parentElement: null,
    getAttribute: () => null,
    closest(selector) {
      if (selector === '[data-fleet-panel="root"]') return inPanel ? panelRoot : null
      if (selector === '[data-conversation-session]') return sessionSeat
      if (selector === 'a[href]') return kind === 'anchor' ? anchor : null
      if (selector === 'code') return code
      if (selector === 'button, [role="button"], [role="link"]') {
        if (kind === 'chip') return chip
        if (kind === 'rolecard') return card
        return null
      }
      return null
    },
  }
  return target
}

test('client bundle exports the plugin entry points', () => {
  assert.equal(client.__id, 'fleetcord')
  assert.equal(client.name, 'fleetcord')
  assert.deepEqual(client.inject, ['slots', 'layout', 'sessions'])
  assert.equal(typeof client.apply, 'function')
  assert.equal(typeof client.__internals, 'object')
})

test('hasSidebarSurface only reports a mounted surface for the clicked session', () => {
  assert.equal(hasSidebarSurface(undefined, 'session-a'), false)
  assert.equal(hasSidebarSurface({}, 'session-a'), false)
  assert.equal(hasSidebarSurface({ screen: () => undefined }, 'session-a'), false)
  assert.equal(hasSidebarSurface({ screen: () => ({ sessionId: 'session-a' }) }, 'session-a'), false, 'no surface object')
  assert.equal(hasSidebarSurface({ screen: () => ({ sessionId: 'session-a', surface: {} }) }, 'session-a'), true)
  assert.equal(hasSidebarSurface({ screen: () => ({ sessionId: 'session-a', surface: {} }) }, 'session-b'), false)
  // Session ids match across the `session-<uuid>` and bare <uuid> spellings.
  assert.equal(hasSidebarSurface({ screen: () => ({ sessionId: 'session-abc', surface: {} }) }, 'abc'), true)
  assert.equal(hasSidebarSurface({ screen: () => { throw new Error('boom') } }, 'session-a'), false)
  // A host face that cannot name its on-screen session is not trusted.
  assert.equal(hasSidebarSurface({ mountedSurface: () => ({}) }, 'session-a'), false)
})

test('a click with no host surface opens the Fleet preview fallback', () => {
  const opened = []
  const took = fileLinkClick(fakeTarget({ path: 'D:/repo/docs/report.md' }), {
    sidebarRight: undefined,
    openPreview: (path) => opened.push(path),
  })
  assert.equal(took, true)
  assert.deepEqual(opened, ['D:/repo/docs/report.md'])
})

test('a click with a mounted host surface is left to the host (native behavior)', () => {
  const opened = []
  const sidebarRight = { screen: () => ({ sessionId: 'session-a', surface: {} }) }
  const took = fileLinkClick(fakeTarget({ path: 'D:/repo/docs/report.md', sessionId: 'session-a' }), {
    sidebarRight,
    openPreview: (path) => opened.push(path),
  })
  assert.equal(took, false)
  assert.deepEqual(opened, [])
})

test('a surface for another session still falls back (host cannot serve that file)', () => {
  const opened = []
  const sidebarRight = { screen: () => ({ sessionId: 'session-a', surface: {} }) }
  const took = fileLinkClick(fakeTarget({ path: 'D:/repo/docs/report.md', sessionId: 'session-b' }), {
    sidebarRight,
    openPreview: (path) => opened.push(path),
  })
  assert.equal(took, true)
  assert.deepEqual(opened, ['D:/repo/docs/report.md'])
})

test('clicks outside the Fleet panel are never intercepted', () => {
  const opened = []
  const took = fileLinkClick(fakeTarget({ path: 'D:/repo/docs/report.md', inPanel: false }), {
    openPreview: (path) => opened.push(path),
  })
  assert.equal(took, false)
  assert.deepEqual(opened, [])
})

test('file chips resolve through their title, not their short label', () => {
  const fromChip = []
  fileLinkClick(fakeTarget({ path: '@D:/repo/state/report.md', kind: 'chip' }), {
    openPreview: (path) => fromChip.push(path),
  })
  assert.deepEqual(fromChip, ['D:/repo/state/report.md'])
})

test('the optional sidebar lookup never runs for a non-file click', () => {
  let looked = 0
  const took = fileLinkClick(fakeTarget({ path: 'not a path' }), {
    readSidebarRight: () => { looked += 1; return undefined },
    openPreview: () => {},
  })
  assert.equal(took, false)
  assert.equal(looked, 0)
})

test('a Cordis-like context that throws on direct service access still yields the service', () => {
  const service = { screen: () => undefined }
  const ctx = Object.defineProperty({ get: () => service }, 'sidebarRight', {
    get() { throw new Error('service is not injected') },
  })
  assert.equal(client.__internals.sidebarRightService(ctx), service)
  const throwing = Object.defineProperty({}, 'sidebarRight', {
    get() { throw new Error('service is not injected') },
  })
  assert.equal(client.__internals.sidebarRightService(throwing), undefined)
})

test('a composite role=button task card is not mistaken for a file link', () => {
  const opened = []
  const took = fileLinkClick(fakeTarget({ path: 'T01 修复文档预览 → 更新 docs/plan.md', kind: 'rolecard' }), {
    openPreview: (path) => opened.push(path),
  })
  assert.equal(took, false)
  assert.deepEqual(opened, [])
})

test('dot-relative links to extensionless files stay in the Fleet preview', () => {
  const opened = []
  fileLinkClick(fakeTarget({ path: '../LICENSE' }), { openPreview: (path) => opened.push(path) })
  assert.equal(opened.length, 1)
  assert.ok(opened[0].endsWith('LICENSE'))
  const html = renderMarkdown('[LICENSE](../LICENSE)', '/repo/docs/readme.md')
  assert.ok(html.includes('href="/repo/LICENSE"'))
})

test('heading-fragment document links resolve to the document itself', () => {
  assert.equal(decodeReferenceLabel('docs/development.md#3-workflow'), 'docs/development.md')
  const opened = []
  fileLinkClick(fakeTarget({ path: 'D:/repo/docs/a.md#section' }), {
    openPreview: (path) => opened.push(path),
  })
  assert.deepEqual(opened, ['D:/repo/docs/a.md'])
  const html = renderMarkdown('[x](docs/a.md#section)', '/repo/readme.md')
  assert.match(html, /href="\/repo\/docs\/a.md"/)
  // External targets keep their anchor.
  const external = renderMarkdown('[e](https://example.com/guide.md#section)')
  assert.ok(external.includes('href="https://example.com/guide.md#section"'))
})

test('non-file clicks are ignored', () => {
  const opened = []
  const took = fileLinkClick(fakeTarget({ path: 'not a path' }), {
    openPreview: (path) => opened.push(path),
  })
  assert.equal(took, false)
  assert.deepEqual(opened, [])
})

test('an inline-code label inside a non-file anchor is left to the browser', () => {
  // `[`docs/a.md`](https://example.com/guide)` renders <a><code>…; the visible
  // code label must not turn an external/mail/fragment anchor into a file click.
  for (const href of ['https://example.com/guide', 'mailto:team@example.com', '#section']) {
    const opened = []
    const took = fileLinkClick(
      fakeTarget({ path: href, code: inlineCode('docs/a.md') }),
      { openPreview: (path) => opened.push(path) },
    )
    assert.equal(took, false, href)
    assert.deepEqual(opened, [], href)
  }
  // A local file anchor with the same inline-code label still opens the file.
  const opened = []
  const took = fileLinkClick(
    fakeTarget({ path: 'docs/a.md', code: inlineCode('docs/a.md') }),
    { openPreview: (path) => opened.push(path) },
  )
  assert.equal(took, true)
  assert.deepEqual(opened, ['docs/a.md'])
  // A bare inline-code path (no anchor) keeps its standalone-file behavior.
  const bare = []
  assert.equal(
    fileLinkClick(
      fakeTarget({ path: 'docs/report.md', kind: 'other', code: inlineCode('docs/report.md') }),
      { openPreview: (path) => bare.push(path) },
    ),
    true,
  )
  assert.deepEqual(bare, ['docs/report.md'])
})

test('scheme-relative links stay external instead of becoming local paths', () => {
  // `//example.com/guide.md` is a scheme-relative URL, not a POSIX absolute
  // path: the preview keeps the anchor and the click must reach the browser.
  const html = renderMarkdown('[x](//example.com/guide.md)', '/repo/docs/readme.md')
  assert.ok(html.includes('href="//example.com/guide.md"'))
  assert.ok(!html.includes('/repo/docs/example.com'))
  const withFragment = renderMarkdown('[x](//example.com/guide.md#section)')
  assert.ok(withFragment.includes('href="//example.com/guide.md#section"'))
  const target = fakeTarget({ path: '//example.com/guide.md' })
  assert.equal(clickFilePath(target), '')
  const opened = []
  const took = fileLinkClick(target, { openPreview: (path) => opened.push(path) })
  assert.equal(took, false)
  assert.deepEqual(opened, [])
})

test('decodeReferenceLabel accepts references and strips host location suffixes', () => {
  assert.equal(decodeReferenceLabel('@docs/report.md'), 'docs/report.md')
  assert.equal(decodeReferenceLabel('@"docs/a b.md"'), 'docs/a b.md')
  assert.equal(decodeReferenceLabel('docs/report.md:12'), 'docs/report.md')
  assert.equal(decodeReferenceLabel('docs/report.md:12:5'), 'docs/report.md')
  assert.equal(decodeReferenceLabel('docs/report.md#L12-L20'), 'docs/report.md')
  assert.equal(decodeReferenceLabel('docs/report.md#section'), 'docs/report.md')
  assert.equal(decodeReferenceLabel('复制完整路径'), '复制完整路径')
  assert.equal(decodeReferenceLabel(''), '')
})

test('looksLikeFilePath accepts bare filenames but not prose', () => {
  assert.equal(looksLikeFilePath('docs/report.md'), true)
  assert.equal(looksLikeFilePath('D:/repo/docs/report.md'), true)
  assert.equal(looksLikeFilePath('report.md'), true)
  assert.equal(looksLikeFilePath('change-flow.md'), true)
  assert.equal(looksLikeFilePath('../LICENSE'), true)
  assert.equal(looksLikeFilePath('./Makefile'), true)
  assert.equal(looksLikeFilePath('复制完整路径'), false)
  assert.equal(looksLikeFilePath('not a path'), false)
  assert.equal(looksLikeFilePath(''), false)
})

test('bare sibling file links are still intercepted (host Markdown spelling)', () => {
  const opened = []
  const took = fileLinkClick(fakeTarget({ path: 'change-flow.md' }), {
    openPreview: (path) => opened.push(path),
  })
  assert.equal(took, true)
  assert.equal(opened.length, 1)
  assert.ok(opened[0].endsWith('change-flow.md'))
})

test('joinFilePath normalizes dot segments for posix and Windows paths', () => {
  assert.equal(joinFilePath('/repo/docs', 'change-flow.md'), '/repo/docs/change-flow.md')
  assert.equal(joinFilePath('/repo/docs', '../spec/x.md'), '/repo/spec/x.md')
  assert.equal(joinFilePath('D:/repo/docs', './a/../b.md'), 'D:/repo/docs/b.md')
  assert.equal(fileDirname('/repo/docs/development.md'), '/repo/docs')
  assert.equal(fileDirname('D:/repo/a.md'), 'D:/repo')
  assert.equal(fileDirname('a.md'), '')
})

test('relative links in a previewed Markdown resolve against that file directory', () => {
  const html = renderMarkdown(
    '[同目录](change-flow.md)\n\n[上级](../spec/x.md)\n\n[外链](https://example.com/a.md)',
    '/repo/docs/development.md',
  )
  assert.match(html, /href="\/repo\/docs\/change-flow.md"/)
  assert.match(html, /href="\/repo\/spec\/x.md"/)
  assert.ok(html.includes('href="https://example.com/a.md"'))
})

test('openFleetPreview renders markdown for .md files', async () => {
  const original = globalThis.fetch
  globalThis.fetch = async () => ({ ok: true, text: async () => '# 标题\n\n**粗体** 与 `code`' })
  try {
    const shown = []
    openFleetPreview('/srv/work/docs/report.md', (preview) => shown.push(preview))
    assert.equal(shown[0].kind, 'loading')
    await new Promise((resolve) => setTimeout(resolve, 0))
    assert.equal(shown.at(-1).kind, 'markdown')
    assert.match(shown.at(-1).text, /# 标题/)
  } finally {
    globalThis.fetch = original
  }
})

test('openFleetPreview keeps raw text for non-markdown files', async () => {
  const original = globalThis.fetch
  globalThis.fetch = async () => ({ ok: true, text: async () => 'plain body' })
  try {
    const shown = []
    openFleetPreview('/srv/work/notes.txt', (preview) => shown.push(preview))
    await new Promise((resolve) => setTimeout(resolve, 0))
    assert.equal(shown.at(-1).kind, 'text')
  } finally {
    globalThis.fetch = original
  }
})

test('openFleetPreview refuses non-absolute paths without touching fetch', async () => {
  const original = globalThis.fetch
  let fetched = false
  globalThis.fetch = async () => { fetched = true; return { ok: true, text: async () => '' } }
  try {
    const shown = []
    openFleetPreview('docs/report.md', (preview) => shown.push(preview))
    assert.equal(shown.at(-1).kind, 'message')
    assert.match(shown.at(-1).message, /不是绝对路径/)
    assert.equal(fetched, false)
  } finally {
    globalThis.fetch = original
  }
})

test('a late preview response does not reopen a closed drawer', async () => {
  const original = globalThis.fetch
  let release
  globalThis.fetch = () => new Promise((resolve) => { release = resolve })
  try {
    const shown = []
    openFleetPreview('/srv/work/a.md', (preview) => shown.push(preview))
    client.__internals.closeFleetPreview()
    release({ ok: true, text: async () => 'late body' })
    await new Promise((resolve) => setTimeout(resolve, 0))
    assert.equal(shown.some((preview) => preview.kind === 'markdown' || preview.kind === 'text'), false,
      'a response that lands after close must not replace the drawer')
  } finally {
    globalThis.fetch = original
  }
})

test('renderMarkdown renders headings, emphasis, code and safe links', () => {
  const html = renderMarkdown('# 标题\n\n**粗体** 和 `code`\n\n- 一项\n\n[文档](https://example.com/a.md)')
  assert.match(html, /<h1>标题<\/h1>/)
  assert.match(html, /<strong>粗体<\/strong>/)
  assert.match(html, /<code>code<\/code>/)
  assert.match(html, /<ul><li>一项<\/li><\/ul>/)
  assert.ok(html.includes('<a href="https://example.com/a.md" target="_blank" rel="noopener noreferrer">文档</a>'))
})

test('inline code spans stay literal and balanced-paren URLs survive', () => {
  const code = renderMarkdown('`**literal**` and `[x](docs/a.md)`')
  assert.ok(code.includes('<code>**literal**</code>'))
  assert.ok(code.includes('<code>[x](docs/a.md)</code>'))
  assert.ok(!code.includes('<strong>'))
  assert.ok(!code.includes('<a href'))

  const wiki = renderMarkdown('[wiki](https://en.wikipedia.org/wiki/Foo_(bar))')
  assert.ok(wiki.includes('href="https://en.wikipedia.org/wiki/Foo_(bar)"'))

  const labelled = renderMarkdown('[`code`](docs/a.md)', '/repo/readme.md')
  assert.ok(labelled.includes('<a href="/repo/docs/a.md"'))
  assert.ok(labelled.includes('<code>code</code></a>'))
})

test('renderMarkdown escapes raw HTML and drops unsafe link targets', () => {
  const html = renderMarkdown('<script>alert(1)</script>\n\n[x](javascript:alert(1))')
  assert.doesNotMatch(html, /<script>/)
  assert.match(html, /&lt;script&gt;/)
  assert.doesNotMatch(html, /href="javascript:/)
})

test('renderMarkdown refuses scheme-like targets that merely end in a file extension', () => {
  for (const target of [
    'javascript:alert%281%29.md',
    'vbscript:msgbox%281%29.md',
    'data:text/html;base64,PHNjcmlwdD4=.md',
    'file:///repo/a.md',
  ]) {
    const html = renderMarkdown('[x](' + target + ')')
    assert.doesNotMatch(html, /<a /, target)
  }
  const safe = renderMarkdown('[ok](D:/repo/docs/a.md)')
  assert.ok(safe.includes('href="D:/repo/docs/a.md"'))
})

test('renderMarkdown escapes the preview directory when building relative hrefs', () => {
  const html = renderMarkdown('[x](foo.md)', '/repo/evil"><img src=x onerror=alert(1)>/readme.md')
  assert.doesNotMatch(html, /<img /)
  // The whole angle/quote payload stays inside the quoted href value.
  assert.equal(
    html,
    '<p><a href="/repo/evil&quot;&gt;&lt;img src=x onerror=alert(1)&gt;/foo.md" target="_blank" rel="noopener noreferrer">x</a></p>',
  )
})

test('renderMarkdown escapes an href exactly once', () => {
  const html = renderMarkdown('[a](https://example.com/a?x=1&y=2)\n\n[<b>](foo.md)', '/repo/docs/readme.md')
  assert.ok(html.includes('href="https://example.com/a?x=1&amp;y=2"'))
  assert.doesNotMatch(html, /&amp;amp;/)
  assert.match(html, /&lt;b&gt;/)
})

test('the window capture listener preempts the host only when no surface is mounted', () => {
  const opened = []
  const dispose = installFileLinkFallback(() => undefined, () => (path) => opened.push(path))
  try {
    const capture = listeners.find((row) => row.type === 'click' && row.capture === true)
    assert.ok(capture, 'listener must be registered on window with capture=true')
    const event = {
      target: fakeTarget({ path: 'D:/repo/docs/a.md' }),
      defaultPrevented: false,
      propagationStopped: false,
      preventDefault() { this.defaultPrevented = true },
      stopPropagation() { this.propagationStopped = true },
    }
    capture.handler(event)
    assert.equal(event.defaultPrevented, true)
    assert.equal(event.propagationStopped, true)
    assert.deepEqual(opened, ['D:/repo/docs/a.md'])
  } finally {
    dispose()
  }
  assert.equal(listeners.some((row) => row.type === 'click'), false, 'dispose removes the listener')

  // A surface mounted for the clicked session: leave the event to the host.
  const openedWithSurface = []
  const disposeWithSurface = installFileLinkFallback(
    () => ({ screen: () => ({ sessionId: 'session-a', surface: {} }) }),
    () => (path) => openedWithSurface.push(path),
  )
  try {
    const capture = listeners.find((row) => row.type === 'click' && row.capture === true)
    const event = {
      target: fakeTarget({ path: 'D:/repo/docs/a.md', sessionId: 'session-a' }),
      defaultPrevented: false,
      propagationStopped: false,
      preventDefault() { this.defaultPrevented = true },
      stopPropagation() { this.propagationStopped = true },
    }
    capture.handler(event)
    assert.equal(event.defaultPrevented, false)
    assert.equal(event.propagationStopped, false)
    assert.deepEqual(openedWithSurface, [])
  } finally {
    disposeWithSurface()
  }
})

test('renderMarkdown escapes fenced code and keeps it verbatim', () => {
  const html = renderMarkdown('```ts\nconst x = "<b>"\n```')
  assert.match(html, /<pre><code class="language-ts">/)
  assert.match(html, /const x = &quot;&lt;b&gt;&quot;/)
})

test('apply registers the file-link fallback effect', () => {
  const labels = []
  const ctx = {
    slots: { inject: (_slot, callback) => callback(), register: () => () => {} },
    layout: { selectPanel: () => {} },
    sessions: { open: () => {} },
    get: () => undefined,
    effect: (callback, label) => { labels.push(label); callback() },
  }
  client.apply(ctx)
  assert.ok(labels.includes('fleetcord: file-link fallback'))
})
