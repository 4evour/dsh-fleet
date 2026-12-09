#!/usr/bin/env node
/**
 * dsh-fleet build.
 *
 *  1. Generate src/briefing.generated.ts from docs/briefing-commander.md, so the
 *     injected commander briefing has exactly ONE source of truth (the doc).
 *  2. Compile the host half  src/index.ts  -> lib/index.js (ESM).
 *  3. Compile the client half src/client.ts -> build/client.js (CJS body) and
 *     wrap it in the lazy-CJS factory the host's browser `__ModuleLoader__`
 *     expects -> client/client.js.
 *
 * Default runs build into build-staging/ only. The running DSH watches the
 * plugin bundle files and hot-reloads on change, which tears down Fleet's main
 * panel (it looks like "Fleet quit"). Pass `--sync` to copy the staged
 * artifacts into lib/ and client/ — only when DSH is closed.
 *
 * `--check` regenerates the briefing + rebuilds both halves into temp dirs and
 * compares them byte-for-byte with the committed artifacts, so a stale
 * `client/client.js` can no longer pass.
 */
import { execFileSync } from 'node:child_process'
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const checkOnly = process.argv.includes('--check')
const syncMode = process.argv.includes('--sync')
const PACKAGE_JSON = join(root, 'package.json')
// The client module id must equal the package/bundle name, otherwise the host's
// __ModuleLoader__ never resolves it and the panel silently never mounts.
const PLUGIN_ID = JSON.parse(readFileSync(PACKAGE_JSON, 'utf8').replace(/^\uFEFF/, '')).name

const CLIENT_BANNER = 'window.__ModuleLoader__.load({ id: "' + PLUGIN_ID + '", factory: (require) => {\n'
const CLIENT_TRAILER = '\n\treturn module.exports\n}\n})\n'

const BRIEFING_SOURCE = resolve(root, '../../docs/briefing-commander.md')
const BRIEFING_GENERATED = join(root, 'src/briefing.generated.ts')
const STAGING = join(root, 'build-staging')

/** Locate a TypeScript compiler without installing anything in this package. */
function findTsc() {
  if (process.env.TSC && existsSync(process.env.TSC)) return process.env.TSC
  const local = join(root, 'node_modules/typescript/bin/tsc')
  if (existsSync(local)) return local
  return 'tsc'
}

/** Quote one argument so the shell keeps it whole (paths may contain spaces). */
function quoteForShell(value) {
  return '"' + String(value).replace(/"/g, '\\"') + '"'
}

function runTsc(project, outDir) {
  const tsc = findTsc()
  const args = ['-p', join(root, project)]
  if (outDir !== undefined) args.push('--outDir', outDir)
  if (tsc === 'tsc') {
    // PATH fallback: `node tsc` cannot resolve a bare name, so let the shell
    // resolve tsc/tsc.cmd. Every argument is quoted because the repo path (and
    // therefore -p/--outDir) can contain spaces.
    console.warn('[build] no local tsc found; using PATH tsc')
    execFileSync(['tsc', ...args].map(quoteForShell).join(' '), { stdio: 'inherit', shell: true })
    return
  }
  execFileSync(process.execPath, [tsc, ...args], { stdio: 'inherit' })
}

const BRIEFING_HEADING = '## 简报正文（注入版）'
// 2026-11-30: 增加「交付与 MR（代码类任务必守）」强制规则，正文 +190 字符；上限同步放宽到 1750
const BRIEFING_MAX_CHARS = 1750

/** Read text with platform-independent line endings (CRLF checkouts normalise). */
function readText(path) {
  return readFileSync(path, 'utf8').replace(/\r\n/g, '\n')
}

/** Compare text ignoring the checkout's line-ending convention. */
function sameText(actual, expected) {
  if (typeof actual !== 'string' || typeof expected !== 'string') return false
  return actual.replace(/\r\n/g, '\n') === expected.replace(/\r\n/g, '\n')
}

/** Pull the injection body out of the markdown doc (single source of truth). */
function readBriefingFromDocs() {
  if (!existsSync(BRIEFING_SOURCE)) throw new Error('[build] missing briefing doc: ' + BRIEFING_SOURCE)
  const markdown = readText(BRIEFING_SOURCE)
  const heading = markdown.indexOf(BRIEFING_HEADING)
  if (heading < 0) throw new Error('[build] briefing doc has no "' + BRIEFING_HEADING + '" section')
  const afterHeading = markdown.slice(heading + BRIEFING_HEADING.length)
  const endFence = afterHeading.indexOf('\n---')
  if (endFence < 0) throw new Error('[build] briefing section is not closed by a --- line')
  const text = afterHeading.slice(0, endFence).trim()
  if (text === '') throw new Error('[build] briefing section is empty')
  if (text.length > BRIEFING_MAX_CHARS) {
    throw new Error('[build] briefing is ' + text.length + ' chars; the doc caps it at ' + BRIEFING_MAX_CHARS)
  }
  return text
}

function generatedBriefingModule(text) {
  return '// AUTO-GENERATED from docs/briefing-commander.md by scripts/build.mjs.\n' +
    '// Do not edit by hand; edit the doc and run `node scripts/build.mjs`.\n' +
    'export const BRIEFING = ' + JSON.stringify(text) + '\n'
}

/** Read the BRIEFING string literal out of a generated/compiled module. */
function readBriefingLiteral(path) {
  if (!existsSync(path)) return undefined
  const match = readText(path).match(/export const BRIEFING = ("(?:[^"\\]|\\.)*")/)
  if (match === null) return undefined
  try {
    return JSON.parse(match[1])
  } catch {
    return undefined
  }
}

function writeBriefing(expected) {
  if (existsSync(BRIEFING_GENERATED) && sameText(readText(BRIEFING_GENERATED), expected)) return
  writeFileSync(BRIEFING_GENERATED, expected, 'utf8')
}

function wrapClientBody(body) {
  const stripped = body
    .replace(/^"use strict";\r?\n/, '')
    .replace(/Object\.defineProperty\(exports, "__esModule", \{ value: true \}\);\r?\n?/, '')
    .trimEnd()
  return CLIENT_BANNER + '\tvar module = { exports: {} }\n\tvar exports = module.exports\n' + stripped + CLIENT_TRAILER
}

function buildInto(baseDir, clientOutDir, hostOutDir) {
  mkdirSync(baseDir, { recursive: true })
  runTsc('tsconfig.json', hostOutDir)
  runTsc('tsconfig.client.json', clientOutDir)
  const body = readFileSync(join(clientOutDir, 'client.js'), 'utf8')
  return {
    host: readFileSync(join(hostOutDir, 'index.js'), 'utf8'),
    client: wrapClientBody(body),
  }
}

if (checkOnly) {
  let failed = false
  const expectedText = readBriefingFromDocs()
  const expectedBriefing = generatedBriefingModule(expectedText)
  if (!existsSync(BRIEFING_GENERATED) || !sameText(readText(BRIEFING_GENERATED), expectedBriefing)) {
    // The generated module is an input to both compiles, so without a fresh copy
    // a "fresh build" comparison would only prove the artifacts match stale input.
    console.error('[check] src/briefing.generated.ts is stale; run node scripts/build.mjs')
    process.exit(1)
  }
  // Runtime import of the host: compare the literal, not tsc's formatting.
  if (readBriefingLiteral(join(root, 'lib/briefing.generated.js')) !== expectedText) {
    console.error('[check] lib/briefing.generated.js does not match the doc (stale artifact)')
    failed = true
  }
  const work = mkdtempSync(join(tmpdir(), 'dsh-fleet-check-'))
  try {
    const built = buildInto(work, join(work, 'build'), join(work, 'lib'))
    for (const [label, file, expected] of [
      ['lib/index.js', join(root, 'lib/index.js'), built.host],
      ['client/client.js', join(root, 'client/client.js'), built.client],
    ]) {
      const actual = existsSync(file) ? readText(file) : undefined
      if (!sameText(actual, expected)) {
        console.error('[check] ' + label + ' does not match a fresh build (stale artifact)')
        failed = true
      }
    }
  } finally {
    rmSync(work, { recursive: true, force: true })
  }
  if (failed) process.exit(1)
  console.log('[check] briefing, lib/index.js, lib/briefing.generated.js and client/client.js match a fresh build')
  process.exit(0)
}

/**
 * Build into build-staging/ and leave the live bundle files alone. The generated
 * briefing module is a compile input (src/, not a runtime bundle file), so it is
 * still refreshed in place; lib/ and client/ are only touched by --sync.
 */
function stageArtifacts() {
  rmSync(STAGING, { recursive: true, force: true })
  mkdirSync(STAGING, { recursive: true })
  writeBriefing(generatedBriefingModule(readBriefingFromDocs()))
  const built = buildInto(STAGING, join(STAGING, 'build'), join(STAGING, 'lib'))
  mkdirSync(join(STAGING, 'client'), { recursive: true })
  writeFileSync(join(STAGING, 'client/client.js'), built.client)
}

stageArtifacts()
if (syncMode) {
  for (const dir of ['build', 'lib', 'client']) mkdirSync(join(root, dir), { recursive: true })
  copyFileSync(join(STAGING, 'build/client.js'), join(root, 'build/client.js'))
  copyFileSync(join(STAGING, 'lib/briefing.generated.js'), join(root, 'lib/briefing.generated.js'))
  copyFileSync(join(STAGING, 'lib/index.js'), join(root, 'lib/index.js'))
  copyFileSync(join(STAGING, 'client/client.js'), join(root, 'client/client.js'))
  console.log('[build] synced build-staging/ -> lib/index.js, lib/briefing.generated.js, client/client.js')
  console.log('[build] restart DSH to load the new bundle (a running instance is intentionally not hot-reloaded)')
} else {
  console.log('[build] artifacts written to build-staging/ (client/client.js and lib/index.js untouched)')
  console.log('[build] a running DSH is NOT hot-reloaded; close DSH and run `node scripts/build.mjs --sync` to apply')
}
